#!/usr/bin/env python3
"""Paladin Hook 的 Cursor 原生入口（薄适配层）。

Cursor 不是 Claude Code 那套协议，不能复用 `hook_entry.py` 的 stdin 契约。
Cursor 原生 hooks.json（``~/.cursor/hooks.json``，``{"version":1,...}``）挂两类事件：

  * ``preToolUse``         —— 文件写入工具（Write / StrReplace），stdin 是
                             ``{tool_name, tool_input, cwd, ...}``（字段名碰巧与
                             Claude Code 一致，但工具名不同）
  * ``beforeShellExecution``—— shell 命令，stdin 顶层是 ``{command, cwd, ...}``
                             （**不是** ``tool_input.command``）

本文件只做「归一化 + 输出适配」，核验逻辑一字不动，复用
``paladin.integrations.paladin_hook.evaluate_hook_payload``：

  * 把 Cursor 的工具名 / payload 归一化成 paladin_hook 认识的格式；
  * 再按 Cursor 的输出契约回包：
      - 放行  → exit 0 + stdout ``{"permission":"allow"}``（必须是合法 JSON，
                否则 Cursor 的权限类 hook 对空输出/坏 JSON 是 fail-closed，会误拦）
      - 拦截  → exit 2（等价 ``{"permission":"deny"}``）+ stdout deny JSON 反馈理由
      - 内部错误（坏 JSON / 异常）→ fail-open，输出 allow（不设 failClosed）

已知边界（诚实标注）：
  * Cursor 的文件编辑工具名随版本漂移（`StrReplace` / `Edit` / `edit_file`），
    本层做宽匹配映射；未在真实 Cursor 里逐版本核验，故一律 fail-open。
  * 拦截靠 exit 2；`beforeShellExecution` 的 matcher 不设（空 = 全量过一遍），
    普通 shell 命令在 paladin_hook 里无内联 Python 目标即直接放行，不误拦。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from paladin.integrations.paladin_hook import evaluate_hook_payload  # noqa: E402

# Cursor 文件编辑工具名 -> paladin_hook 认识的 Edit（随版本漂移，宽匹配）
_EDIT_TOOL_NAMES = {"StrReplace", "edit_file", "Edit"}


def _first_str(mapping: Dict[str, Any], *keys: str) -> str:
    """取第一个非空字符串值；没有则空串。用于字段宽匹配。"""
    for k in keys:
        v = mapping.get(k)
        if isinstance(v, str) and v:
            return v
    return ""


def normalize_cursor_payload(
    payload: Any, *, event: Optional[str] = None
) -> Dict[str, Any]:
    """把 Cursor 原生 hook payload 归一化成 evaluate_hook_payload 认识的格式。

    - beforeShellExecution：顶层 ``{command, cwd}`` → ``{tool_name:"Shell",
      tool_input:{command}, cwd}``
    - preToolUse：``StrReplace``/``edit_file`` → ``Edit``（字段宽匹配
      file_path/old_string/new_string）；其余工具名（Write/Shell/Bash/Edit）透传。
    """
    if not isinstance(payload, dict):
        return {"tool_name": "", "tool_input": {}}

    event = event or payload.get("hook_event_name") or "preToolUse"
    cwd = str(payload.get("cwd") or "")

    if event == "beforeShellExecution":
        command = str(payload.get("command") or "")
        return {
            "tool_name": "Shell",
            "tool_input": {"command": command},
            "cwd": cwd,
        }

    # preToolUse（默认）：字段名与 Claude Code 一致，但工具名不同
    tool = str(payload.get("tool_name") or payload.get("tool") or "")
    tool_input = payload.get("tool_input") or payload.get("arguments") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}

    if tool in _EDIT_TOOL_NAMES:
        # 转成 paladin_hook 认识的 Edit；字段宽匹配（ptuf reshape_edit 佐证
        # 规范名是 file_path / old_string / new_string，回退多种拼写）。
        return {
            "tool_name": "Edit",
            "tool_input": {
                "file_path": _first_str(tool_input, "file_path", "filePath", "path"),
                "old_string": _first_str(tool_input, "old_string", "old_str", "oldText", "old"),
                "new_string": _first_str(tool_input, "new_string", "new_str", "newText", "new"),
            },
            "cwd": cwd,
        }

    return {"tool_name": tool, "tool_input": tool_input, "cwd": cwd}


def _emit_allow(out) -> None:
    out.write(json.dumps({"permission": "allow"}) + "\n")


def main(
    argv: Optional[list] = None,
    stdin: Optional[Any] = None,
    stdout: Optional[Any] = None,
    stderr: Optional[Any] = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="paladin-cursor-hook",
        description="Paladin hook thin adapter for Cursor (stdin JSON -> exit 0/2 + permission JSON)",
    )
    parser.add_argument("--store", default=None, help="Capsule store directory")
    parser.add_argument(
        "--event",
        default=None,
        choices=["preToolUse", "beforeShellExecution"],
        help="Cursor hook event (falls back to payload.hook_event_name)",
    )
    ns, _unknown = parser.parse_known_args(argv)

    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr

    raw = in_stream.read()
    if not raw.strip():
        # 空输入：fail-open，输出合法 allow（空输出会被 Cursor 当 invalid JSON 误拦）
        _emit_allow(out_stream)
        return 0

    try:
        payload = json.loads(raw)
    except ValueError as exc:
        err_stream.write(f"[paladin-cursor-hook] invalid stdin JSON: {exc} (fail-open)\n")
        _emit_allow(out_stream)
        return 0

    try:
        normalized = normalize_cursor_payload(payload, event=ns.event)
        code, err = evaluate_hook_payload(
            normalized,
            store_dir=ns.store,
            strict=False,  # 始终 fail-open：误报刚修、未在真实 Cursor 验证过
        )
    except Exception as exc:  # noqa: BLE001 - fail-open 兜底
        err_stream.write(f"[paladin-cursor-hook] internal error: {exc} (fail-open)\n")
        _emit_allow(out_stream)
        return 0

    if code == 2:
        reason = (err or "blocked by paladin verify_code").strip()
        out_stream.write(json.dumps(
            {
                "permission": "deny",
                "agent_message": reason,
                "user_message": "Paladin 防幻觉门禁拦截了这次操作，请修正代码后重试。",
            },
            ensure_ascii=False,
        ) + "\n")
        err_stream.write(err)
        return 2

    _emit_allow(out_stream)
    if err:
        # fail-open 放行但有内部警告：写 stderr 供排查，不影响放行
        err_stream.write(err)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
