"""内置适配器：python_ast（复用 verify_code 的核验规则）、repo_grep、source_grounding。

适配器只回答一个问题：关于这条断言，库房里有没有明确证据或反证？
拿不准就返回 UNVERIFIED，绝不因为「没搜到」就判 BLOCKED。

事实类用 source_grounded：调用方必须交出 source_text 才可能 verified；
`fact` kind 故意不注册，保持「无来源即留白」的既有契约。
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from ..experience.mcp_tools import (
    _check_references,
    _module_exported_names,
    _module_exists,
    _reference_roots,
)
from .claim import AdapterResult, ClaimStatus, register_adapter
from .fact_grounding import grounding_adapter

_SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "build", "dist", ".tox",
}
_SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def _inside_root(rel: str) -> bool:
    """跨平台判定相对路径：拒绝绝对路径、盘符、UNC、.. 越界。"""
    if not rel:
        return False
    p = Path(rel)
    if p.is_absolute() or os.path.isabs(rel) or os.path.splitdrive(rel)[0]:
        return False
    if rel.startswith(("/", "\\")) or ".." in p.parts:
        return False
    return True


def _add_parser_names(tree: ast.AST) -> List[str]:
    """从 argparse 代码里抽 add_parser('name') 的字面子命令名。"""
    names: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        is_add_parser = (
            isinstance(fn, ast.Attribute) and fn.attr == "add_parser"
        ) or (isinstance(fn, ast.Name) and fn.id == "add_parser")
        if not is_add_parser or not node.args:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            names.append(first.value)
    return names


def python_ast_adapter(
    claim: Dict[str, Any], root: Path, policy: Dict[str, Any]
) -> AdapterResult:
    """python_import / python_code：模块与顶层符号存在性。规则同源 verify_code。"""
    kind = str(claim.get("kind") or "")
    file_path_raw = claim.get("file_path")
    file_path = Path(file_path_raw) if file_path_raw else None
    if file_path is not None and not file_path.is_absolute():
        file_path = root / file_path

    if kind == "python_code":
        code = claim.get("code")
        if not isinstance(code, str) or not code.strip():
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason="python_code claim requires non-empty 'code'"
            )
    elif kind == "python_import":
        module = str(claim.get("module") or "").strip()
        if not module or not _SAFE_NAME.match(module):
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason="python_import requires a valid dotted module name"
            )
        symbol = claim.get("symbol")
        symbol_s = str(symbol).strip() if symbol else ""
        if symbol_s and not _SAFE_NAME.match(symbol_s):
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason="invalid symbol name; unverified rather than blocked"
            )
        code = f"from {module} import {symbol_s}\n" if symbol_s else f"import {module}\n"
    else:
        return AdapterResult(ClaimStatus.UNVERIFIED, reason=f"unsupported kind {kind!r}")

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return AdapterResult(ClaimStatus.UNVERIFIED, reason=f"syntax error in claim: {exc.msg}")

    verify_policy = dict(policy)
    verify_policy.setdefault("check_references", True)
    violations = _check_references(tree, policy=verify_policy, cwd=root, file_path=file_path)
    if violations:
        return AdapterResult(
            ClaimStatus.BLOCKED,
            evidence=list(violations),
            reason="reference does not exist in project or environment",
            raw={"code": code},
        )

    # 通过存在性核验 ≠ 一定能确定导出：动态包给了 None，只能留白
    if kind == "python_import" and claim.get("symbol"):
        module = str(claim.get("module") or "")
        symbol_s = str(claim.get("symbol") or "")
        roots = _reference_roots(verify_policy, root, file_path)
        exported = _module_exported_names(module, roots)
        if exported is None:
            return AdapterResult(
                ClaimStatus.UNVERIFIED,
                reason=f"cannot statically confirm exports of {module!r} (dynamic or extension module)",
                raw={"code": code},
            )
        if symbol_s not in exported and not _module_exists(f"{module}.{symbol_s}", roots):
            return AdapterResult(
                ClaimStatus.UNVERIFIED,
                reason=f"{symbol_s!r} not in static exports of {module!r}; dynamic re-export possible",
                raw={"code": code},
            )
    return AdapterResult(
        ClaimStatus.VERIFIED,
        evidence=[f"reference check passed: {code.strip()}"],
        reason="module and symbol exist",
        raw={"code": code},
    )


def repo_grep_adapter(
    claim: Dict[str, Any], root: Path, policy: Dict[str, Any]
) -> AdapterResult:
    """cli_subcommand / path_exists / symbol_exists：仓库内可判定的事实。"""
    kind = str(claim.get("kind") or "")
    if not root.is_dir():
        return AdapterResult(ClaimStatus.UNVERIFIED, reason=f"root is not a directory: {root}")

    if kind == "cli_subcommand":
        sub = str(claim.get("subcommand") or "").strip()
        if not sub or not _SAFE_NAME.match(sub):
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason="cli_subcommand requires a valid name"
            )
        targets = claim.get("targets") or ["paladin/cli.py"]
        if isinstance(targets, str):
            targets = [targets]
        targets = [str(t) for t in targets if _inside_root(str(t))]
        if not targets:
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason="no in-root CLI target to inspect"
            )
        found_at: List[str] = []
        for raw in targets:
            path = (root / raw) if not Path(raw).is_absolute() else Path(raw)
            try:
                source = path.read_text(encoding="utf-8")
                tree = ast.parse(source)
            except (OSError, SyntaxError, ValueError):
                continue
            for name in _add_parser_names(tree):
                if name == sub:
                    found_at.append(f"{raw}: add_parser({sub!r})")
        if found_at:
            return AdapterResult(
                ClaimStatus.VERIFIED, evidence=found_at, reason="subcommand registered in CLI source"
            )
        # 能解析到入口文件，才可确定「不存在」；一个都没读到就是没证据
        readable = 0
        for raw in targets:
            path = (root / raw) if not Path(raw).is_absolute() else Path(raw)
            try:
                ast.parse(path.read_text(encoding="utf-8"))
                readable += 1
            except (OSError, SyntaxError, ValueError):
                continue
        if readable:
            return AdapterResult(
                ClaimStatus.BLOCKED,
                evidence=[f"no add_parser({sub!r}) in {readable} readable CLI source(s)"],
                reason="subcommand is not registered",
            )
        return AdapterResult(
            ClaimStatus.UNVERIFIED, reason="CLI source not readable; cannot decide"
        )

    if kind == "path_exists":
        rel = str(claim.get("path") or "").strip()
        if not _inside_root(rel):
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason="path_exists needs a relative path inside root"
            )
        target = root / rel
        if target.exists():
            return AdapterResult(
                ClaimStatus.VERIFIED,
                evidence=[f"{rel} exists"],
                reason="path found in project",
            )
        return AdapterResult(
            ClaimStatus.BLOCKED,
            evidence=[f"{rel} not found under root"],
            reason="path does not exist in project",
        )

    if kind == "symbol_exists":
        rel = str(claim.get("path") or "").strip()
        symbol = str(claim.get("symbol") or "").strip()
        if not _inside_root(rel):
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason="symbol_exists needs a relative file path"
            )
        if not symbol or not _SAFE_NAME.match(symbol):
            return AdapterResult(ClaimStatus.UNVERIFIED, reason="invalid symbol name")
        target = root / rel
        try:
            tree = ast.parse(target.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError) as exc:
            return AdapterResult(
                ClaimStatus.UNVERIFIED, reason=f"cannot read/parse {rel}: {type(exc).__name__}"
            )
        found = False
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found = found or node.name == symbol
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    for sub in ast.walk(t):
                        if isinstance(sub, ast.Name) and sub.id == symbol:
                            found = True
        if found:
            return AdapterResult(
                ClaimStatus.VERIFIED, evidence=[f"{symbol} defined in {rel}"], reason="symbol found"
            )
        return AdapterResult(
            ClaimStatus.BLOCKED,
            evidence=[f"no top-level definition of {symbol!r} in {rel}"],
            reason="symbol not defined in target file",
        )

    return AdapterResult(ClaimStatus.UNVERIFIED, reason=f"unsupported kind {kind!r}")


register_adapter(
    "python_ast", python_ast_adapter, ["python_import", "python_code"]
)
register_adapter(
    "repo_grep", repo_grep_adapter, ["cli_subcommand", "path_exists", "symbol_exists"]
)
# 事实类：只有显式带来源的 source_grounded 才分派；裸 fact 仍无适配器（保持留白契约）
register_adapter(
    "source_grounding", grounding_adapter, ["source_grounded"]
)
