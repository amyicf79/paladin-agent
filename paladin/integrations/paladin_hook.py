#!/usr/bin/env python3
"""Paladin PreToolUse 硬门禁 Hook（Claude Code Hook 协议，零依赖）。

宿主在工具执行前把 JSON 从 stdin 传入，本脚本提取待写入/执行的 Python 代码，
复用 MCP `verify_code` 的同一套 AST 策略检查：
  * exit 0  放行（stdout 保持静默）
  * exit 2  硬拦截（违规原因写 stderr，宿主会反馈给 Agent）
  * 内部错误（坏 JSON / 异常 / 扫描器报错）：默认 Fail-Open（exit 0 + stderr 警告），
    传 --strict 或设 PALADIN_HOOK_STRICT=1 切为 Fail-Closed（exit 2）。

覆盖范围（第一版）：
  * Write / write_file：.py 文件全文
  * Edit / MultiEdit：优先把 old_string -> new_string 应用到磁盘文件后扫描完整新文件；
    文件不可读/匹配失败时退回片段扫描（片段无法解析时只做高危模式兜底，不误杀局部编辑）
  * Bash / run_terminal_cmd：仅提取内联 `python -c "..."` 与 `python - <<EOF` 代码做 AST 扫描

已知未覆盖（诚实边界）：shell 重定向写 .py、非 .py 文件里的代码、pip/npm 等命令、
   以及不经过本 hook 的任何执行路径。真正的强制拦截需要宿主侧挂载 Hook / 代理层。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from paladin.experience.mcp_tools import PaladinTools
from paladin.experience.store import CapsuleStore

DEFAULT_STORE = "~/.paladin/capsules"
TARGET_TOOLS = {"Write", "Edit", "MultiEdit", "Bash", "write_file", "run_terminal_cmd"}
_PY_SUFFIXES = (".py", ".pyw")

# 仅在 Edit 片段无法解析为 Python 时使用的高危模式兜底（避免局部编辑被误杀）
_HIGH_RISK_RE = re.compile(
    r"(os\.system\s*\(|os\.popen\s*\(|subprocess\.\w+\s*\(|"
    r"eval\s*\(|exec\s*\(|__import__\s*\(|getattr\s*\([^)]*\b(?:system|popen)\b)"
)


def _is_python_path(path: str) -> bool:
    return str(path).lower().endswith(_PY_SUFFIXES)


def _strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1]
    return token


def _looks_like_python(token: str) -> bool:
    name = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in ("python", "python3", "py", "py.exe") or name.startswith("python")


def _prepare_snippet(code: str) -> Optional[str]:
    """尽量把 Edit 片段包装成可解析模块；解析不了返回 None。"""
    candidates = [
        code,
        "def __paladin_snippet__():\n" + textwrap.indent(textwrap.dedent(code), "    "),
    ]
    for cand in candidates:
        try:
            compile(cand, "<paladin-snippet>", "exec")
            return cand
        except (SyntaxError, ValueError):
            continue
    return None


def _fallback_pattern_violations(code: str) -> List[str]:
    hits = sorted(set(m.group(1).strip() for m in _HIGH_RISK_RE.finditer(code)))
    return [f"unparseable snippet contains high-risk pattern: {h}" for h in hits]


def _apply_edits_to_disk(path: str, edits: List[Any], cwd: str) -> Optional[str]:
    full = Path(path)
    if not full.is_absolute():
        full = Path(cwd) / full
    try:
        base = full.read_text(encoding="utf-8")
    except OSError:
        return None
    for ed in edits:
        if not isinstance(ed, dict):
            return None
        old, new = ed.get("old_string"), ed.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str):
            return None
        if old == "":
            base = base + new
        elif old not in base:
            return None
        elif ed.get("replace_all"):
            base = base.replace(old, new)
        else:
            base = base.replace(old, new, 1)
    return base


def _extract_python_commands(command: str) -> List[str]:
    """从 Bash 命令中提取可做 AST 检查的内联 Python 代码。"""
    codes: List[str] = []
    heredoc_re = re.compile(
        r"\b(?:[\w./\\-]*python(?:\d+(?:\.\d+)?)?(?:\.exe)?|py(?:\.exe)?)\b"
        r"[^\n]*?<<-?\s*['\"]?(\w+)['\"]?\s*\n(.*?)\n\1(?:\n|$)",
        re.S | re.I,
    )
    for m in heredoc_re.finditer(command):
        codes.append(textwrap.dedent(m.group(2)))

    try:
        tokens = shlex.split(command, posix=(os.name != "nt"))
    except ValueError:
        tokens = command.split()
    for i, tok in enumerate(tokens):
        if tok != "-c" or i == 0 or i + 1 >= len(tokens):
            continue
        j = i - 1
        while j > 0 and tokens[j].startswith("-"):
            j -= 1
        if _looks_like_python(_strip_quotes(tokens[j])):
            codes.append(_strip_quotes(tokens[i + 1]))
    return codes


def _collect_targets(
    tool: str, tool_input: Dict[str, Any], cwd: str
) -> Tuple[List[Tuple[str, str]], List[str]]:
    """返回 (待 verify_code 扫描的 (label, code), 预先命中的违规)。"""
    targets: List[Tuple[str, str]] = []
    pre_violations: List[str] = []

    if tool in ("Write", "write_file"):
        path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        content = tool_input.get("content")
        if _is_python_path(path) and isinstance(content, str):
            targets.append((path or "Write", content))
        return targets, pre_violations

    if tool in ("Edit", "MultiEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        if not _is_python_path(path):
            return targets, pre_violations
        if tool == "MultiEdit":
            edits = tool_input.get("edits")
            if not isinstance(edits, list):
                edits = []
        else:
            edits = [tool_input]
        full_new = _apply_edits_to_disk(path, edits, cwd)
        if full_new is not None:
            targets.append((path, full_new))
            return targets, pre_violations
        for idx, ed in enumerate(edits):
            if not isinstance(ed, dict):
                continue
            new_str = ed.get("new_string")
            if not isinstance(new_str, str) or not new_str.strip():
                continue
            prepared = _prepare_snippet(new_str)
            if prepared is not None:
                targets.append((f"{path}#edit{idx}", prepared))
            else:
                for h in _fallback_pattern_violations(new_str):
                    pre_violations.append(f"{path}#edit{idx}: {h}")
        return targets, pre_violations

    if tool in ("Bash", "run_terminal_cmd"):
        command = str(tool_input.get("command") or "")
        for idx, code in enumerate(_extract_python_commands(command)):
            targets.append((f"Bash:inline-python[{idx}]", code))
    return targets, pre_violations


def _internal(msg: str, strict: bool) -> Tuple[int, str]:
    mode = "fail-closed" if strict else "fail-open"
    return (2 if strict else 0), f"[paladin-hook] internal error: {msg} ({mode})\n"


def evaluate_hook_payload(
    payload: Any,
    *,
    store_dir: Optional[str] = None,
    strict: bool = False,
    base_cwd: Optional[str] = None,
) -> Tuple[int, str]:
    """评估一条 PreToolUse payload，返回 (exit_code, stderr_text)。"""
    try:
        if not isinstance(payload, dict):
            return _internal("hook payload is not a JSON object", strict)
        tool = str(payload.get("tool_name") or payload.get("tool") or "")
        tool_input = payload.get("tool_input") or payload.get("arguments") or {}
        if tool not in TARGET_TOOLS or not isinstance(tool_input, dict):
            return 0, ""

        cwd = str(payload.get("cwd") or base_cwd or os.getcwd())
        targets, pre_violations = _collect_targets(tool, tool_input, cwd)
        if not targets and not pre_violations:
            return 0, ""

        store = store_dir or os.getenv("PALADIN_CAPSULE_DIR") or DEFAULT_STORE
        tools = PaladinTools(CapsuleStore(Path(store).expanduser()), cwd=cwd)

        all_violations = list(pre_violations)
        for label, code in targets:
            res = tools.verify_code({"code": code})
            if not isinstance(res, dict):
                return _internal(f"verify_code returned non-dict for {label}", strict)
            if "error" in res:
                return _internal(f"verify_code error on {label}: {res['error']}", strict)
            if not res.get("passed"):
                violations = res.get("violations") or ["blocked by AST policy"]
                for v in violations:
                    all_violations.append(f"{label}: {v}")

        if all_violations:
            msg = (
                "[paladin-gate BLOCKED] verify_code rejected this action:\n- "
                + "\n- ".join(all_violations)
                + "\nRevise the code or call recall_experience first.\n"
            )
            return 2, msg
        return 0, ""
    except Exception as exc:  # noqa: BLE001 - 兜底策略由 strict 决定 fail-open / fail-closed
        return _internal(f"{type(exc).__name__}: {exc}", strict)


def main(
    argv: Optional[List[str]] = None,
    stdin: Optional[Any] = None,
    stderr: Optional[Any] = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="paladin-hook",
        description="Paladin PreToolUse hard gate hook (stdin JSON -> exit 0/2)",
    )
    parser.add_argument("--store", default=None, help="Capsule store directory")
    parser.add_argument(
        "--strict", action="store_true",
        help="Fail-Closed on internal errors (bad JSON / scanner crash)",
    )
    ns, _unknown = parser.parse_known_args(argv)

    in_stream = stdin if stdin is not None else sys.stdin
    err_stream = stderr if stderr is not None else sys.stderr
    strict = bool(
        ns.strict
        or os.getenv("PALADIN_HOOK_STRICT", "").strip().lower() in ("1", "true", "yes", "on")
    )
    raw = in_stream.read()
    if not raw.strip():
        return 0

    try:
        payload = json.loads(raw)
    except ValueError as exc:
        code, msg = _internal(f"invalid stdin JSON: {exc}", strict)
        err_stream.write(msg)
        return code

    code, msg = evaluate_hook_payload(payload, store_dir=ns.store, strict=strict)
    if msg:
        err_stream.write(msg)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
