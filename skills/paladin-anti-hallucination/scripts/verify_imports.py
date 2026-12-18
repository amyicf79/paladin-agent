#!/usr/bin/env python3
"""verify_imports.py — 零依赖 Python 导入/符号存在性核验（防编造 API / 路径）。

用法:
    python verify_imports.py path/to/file.py [more.py ...] [--root .] [--json]

规则（与 paladin verify_code 的 undefined_reference 同源）:
  1. import a.b / from a.b import X：模块必须能在 root、root/src、文件目录或 sys.path 中定位到
     （.py 文件 / 包目录 / 命名空间包 / 标准库 / 内建模块）。
  2. from a.b import X：模块存在时，X 必须是该模块顶层静态可确认的定义/赋值/导入；
     `from pkg import submodule` 视为合法。
  3. 相对导入按文件所在目录与 --root 解析；无法解析时跳过（不误报）。
  4. 模块含 `*` 导入、`__getattr__`、二进制扩展或命名空间包时跳过符号检查。

退出码：0 = 全部通过；1 = 有违规或语法错误；2 = 用法错误。

核验轨迹：每次运行追加一条到 ~/.paladin/verify-trace.jsonl（可由
PALADIN_VERIFY_TRACE 覆盖）；写盘失败不影响判定。轨迹三态与 verify_claim 对齐。
"""
from __future__ import annotations

import argparse
import ast
import difflib
import importlib.util
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional

_TRACE_ENV = "PALADIN_VERIFY_TRACE"
_TRACE_DEFAULT = "~/.paladin/verify-trace.jsonl"


def _trace(verifier: str, subject: str, verdict: str, violations: int, detail: str = "") -> None:
    """旁路留痕，零依赖；任何失败都静默跳过，绝不干扰核验结果。"""
    try:
        raw = os.environ.get(_TRACE_ENV, "").strip()
        target = Path(raw if raw else _TRACE_DEFAULT).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        prior: List[dict] = []
        try:
            for line in target.read_text(encoding="utf-8").splitlines()[-500:]:
                row = json.loads(line)
                if isinstance(row, dict):
                    prior.append(row)
        except (OSError, ValueError):
            pass
        fix_state = "first_pass"
        for row in reversed(prior):
            if row.get("subject") == subject:
                fix_state = "after_fix" if row.get("verdict") in ("blocked", "unverified") else "first_pass"
                break
        entry: Dict[str, object] = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "verifier": verifier,
            "subject": subject,
            "verdict": verdict if verdict in ("verified", "unverified", "blocked") else "unverified",
            "violations": max(0, int(violations)),
            "fix_state": fix_state,
        }
        if detail:
            entry["detail"] = detail[:500]
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _dedupe_dirs(paths: List[Path]) -> List[Path]:
    out: List[Path] = []
    seen = set()
    for p in paths:
        try:
            rp = p.resolve()
        except OSError:
            continue
        if rp.is_dir() and rp not in seen:
            seen.add(rp)
            out.append(rp)
    return out


def _locate_module(module: str, roots: List[Path]) -> Optional[Path]:
    if not module:
        return None
    parts = module.split(".")
    for root in roots:
        base = root.joinpath(*parts)
        if base.is_dir():
            init = base / "__init__.py"
            return init if init.is_file() else base
        py = base.with_suffix(".py")
        if py.is_file():
            return py
    return None


def _module_exists(module: str, roots: List[Path]) -> bool:
    if _locate_module(module, roots) is not None:
        return True
    root = module.split(".")[0]
    if root in sys.builtin_module_names:
        return "." not in module
    if root in getattr(sys, "stdlib_module_names", frozenset()):
        if "." not in module:
            return True
        try:
            return importlib.util.find_spec(module) is not None
        except Exception:
            return False
    if _locate_module(root, roots) is not None:
        return False
    try:
        return importlib.util.find_spec(module) is not None
    except Exception:
        return False


def _collect_exported_names(body: List[ast.stmt], names: set) -> bool:
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == "__getattr__":
                return False
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for sub in ast.walk(t):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name == "*":
                    return False
                names.add(a.asname or a.name)
        elif isinstance(node, ast.If):
            if not _collect_exported_names(node.body, names):
                return False
            if not _collect_exported_names(node.orelse, names):
                return False
        elif isinstance(node, ast.Try):
            if not _collect_exported_names(node.body, names):
                return False
            for h in node.handlers:
                if not _collect_exported_names(h.body, names):
                    return False
            if not _collect_exported_names(node.orelse, names):
                return False
            if not _collect_exported_names(node.finalbody, names):
                return False
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            if not _collect_exported_names(node.body, names):
                return False
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            if isinstance(node, (ast.For, ast.AsyncFor)):
                for sub in ast.walk(node.target):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
            if not _collect_exported_names(node.body, names):
                return False
            if not _collect_exported_names(node.orelse, names):
                return False
    return True


def _module_exported_names(module: str, roots: List[Path]) -> Optional[set]:
    path = _locate_module(module, roots)
    if path is None:
        return None
    if path.is_dir():
        init = path / "__init__.py"
        if not init.is_file():
            return None
        path = init
    if path.suffix not in (".py", ".pyw"):
        return None
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return None
    names: set = set()
    if not _collect_exported_names(tree.body, names):
        return None
    return names


def _resolve_from_module(
    node: ast.ImportFrom, root: Path, file_path: Optional[Path]
) -> Optional[str]:
    if node.level == 0:
        return node.module or ""
    if file_path is None:
        return None
    pkg_dir = file_path.resolve().parent
    for _ in range(node.level - 1):
        pkg_dir = pkg_dir.parent
    try:
        rel = pkg_dir.relative_to(root.resolve())
    except ValueError:
        return None
    base = ".".join(rel.parts)
    if node.module:
        return f"{base}.{node.module}" if base else node.module
    return base


_SKIP_WALK_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "build", "dist", ".tox", ".idea", ".vscode",
}


def _iter_repo_modules(roots: List[Path], limit: int = 1500) -> Iterator[str]:
    """枚举项目内可导入的模块点路径（用于 not found 时的最近邻建议；不扫 sys.path）。"""
    seen = set()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames if d not in _SKIP_WALK_DIRS and not d.startswith(".")
            ]
            for fname in filenames:
                if not fname.endswith((".py", ".pyw")):
                    continue
                rel = Path(dirpath, fname).relative_to(root)
                parts = list(rel.with_suffix("").parts)
                if parts and parts[-1] == "__init__":
                    parts = parts[:-1]
                if not parts:
                    continue
                name = ".".join(parts)
                if name not in seen:
                    seen.add(name)
                    yield name
                    if len(seen) >= limit:
                        return


def _match_score(target: str, cand: str) -> float:
    """最近邻打分：整体相似度 + 末段（模块/文件名）相似度各半，避免公共前缀（paladin.）抬高噪声候选；
    点路径再要求首段（根包名）大致一致，避免不同项目同名末段被当建议；
    单段目标（无 `.`）只用整体相似度，避免 config 这类短名被 `paladin.config` 吸附。"""
    base = difflib.SequenceMatcher(None, target, cand).ratio()
    if "." not in target:
        return base
    tail = difflib.SequenceMatcher(
        None, target.rsplit(".", 1)[-1], cand.rsplit(".", 1)[-1]
    ).ratio()
    score = 0.5 * base + 0.5 * tail
    if "." in cand:
        t_root, c_root = target.split(".", 1)[0], cand.split(".", 1)[0]
        if t_root != c_root and difflib.SequenceMatcher(None, t_root, c_root).ratio() < 0.7:
            return 0.0
    return score


def _close_matches(
    target: str, candidates: List[str], *, n: int = 2, cutoff: float = 0.62, gap: float = 0.05
) -> List[str]:
    """按 _match_score 取最近邻，并过滤掉比最佳候选低太多的噪声候选。"""
    scored = []
    for cand in candidates:
        r = _match_score(target, cand)
        if r >= cutoff:
            scored.append((r, cand))
    if not scored:
        return []
    scored.sort(key=lambda item: (-item[0], item[1]))
    best = scored[0][0]
    return [cand for r, cand in scored[:n] if r >= best - gap]


def _format_suggestion(matches: List[str]) -> str:
    if not matches:
        return ""
    return " (did you mean: " + ", ".join(repr(m) for m in matches) + "?)"


def _close_symbols(symbol: str, exported: set) -> List[str]:
    candidates = sorted(n for n in exported if not n.startswith("__"))
    return _close_matches(symbol, candidates)


def check_source(
    source: str, *, root: Path, file_path: Optional[Path] = None
) -> List[Dict[str, object]]:
    """返回违规列表 [{line, message}]。"""
    violations: List[Dict[str, object]] = []
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [{"line": e.lineno or 0, "message": f"SyntaxError: {e.msg}"}]

    candidates: List[Path] = [root, root / "src"]
    if file_path is not None:
        candidates.append(file_path.parent)
    # 模块建议只扫项目根，不扫 sys.path（stdlib / site-packages 太慢且不该被「建议」）
    project_roots = _dedupe_dirs(list(candidates))
    candidates.extend(Path(p) for p in sys.path if p)
    roots = _dedupe_dirs(candidates)
    export_cache: Dict[str, Optional[set]] = {}
    module_pool: Optional[List[str]] = None

    def _exported(module: str) -> Optional[set]:
        if module not in export_cache:
            export_cache[module] = _module_exported_names(module, roots)
        return export_cache[module]

    def _suggest_module(module: str) -> str:
        nonlocal module_pool
        if module_pool is None:
            module_pool = list(_iter_repo_modules(project_roots))
        return _format_suggestion(_close_matches(module, module_pool))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _module_exists(alias.name, roots):
                    violations.append({
                        "line": getattr(node, "lineno", 0),
                        "message": f"undefined_reference: module '{alias.name}' not found "
                                   f"(imported as {alias.asname or alias.name})"
                                   + _suggest_module(alias.name),
                    })
        elif isinstance(node, ast.ImportFrom):
            module = _resolve_from_module(node, root, file_path)
            if not module:
                continue
            if not _module_exists(module, roots):
                violations.append({
                    "line": getattr(node, "lineno", 0),
                    "message": f"undefined_reference: module '{module}' not found "
                               f"(from {'.' * node.level}{node.module or ''} import ...)"
                               + _suggest_module(module),
                })
                continue
            if module == "__future__":
                continue
            exported = _exported(module)
            if exported is None:
                continue
            for alias in node.names:
                if alias.name == "*" or alias.name in exported:
                    continue
                if _module_exists(f"{module}.{alias.name}", roots):
                    continue
                violations.append({
                    "line": getattr(node, "lineno", 0),
                    "message": f"undefined_reference: module '{module}' has no symbol '{alias.name}'"
                               + _format_suggestion(_close_symbols(alias.name, exported)),
                })
    return violations


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="零依赖 Python 导入/符号存在性核验")
    ap.add_argument("files", nargs="+", help="待检查的 .py 文件；传 - 从 stdin 读取")
    ap.add_argument("--root", default=".", help="项目根目录（默认当前目录）")
    ap.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"root not found: {root}", file=sys.stderr)
        _trace("verify_imports", "<usage-error>", "unverified", 0, f"root not found: {root}")
        return 2

    reports = []
    failed = False
    for raw in args.files:
        if raw == "-":
            source = sys.stdin.read()
            file_path: Optional[Path] = None
            label = "<stdin>"
        else:
            file_path = Path(raw)
            if not file_path.is_absolute():
                file_path = (Path.cwd() / file_path)
            label = str(file_path)
            try:
                source = file_path.read_text(encoding="utf-8")
            except OSError as e:
                reports.append({"file": label, "violations": [{"line": 0, "message": f"cannot read file: {e}"}]})
                failed = True
                _trace("verify_imports", label, "unverified", 1, f"cannot read file: {e}")
                continue
        vs = check_source(source, root=root, file_path=file_path)
        if vs:
            failed = True
        reports.append({"file": label, "violations": vs})
        _trace("verify_imports", label, "blocked" if vs else "verified", len(vs))

    if args.as_json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for rep in reports:
            if not rep["violations"]:
                print(f"OK  {rep['file']}")
                continue
            for v in rep["violations"]:
                line = f":{v['line']}" if v.get("line") else ""
                print(f"FAIL {rep['file']}{line}: {v['message']}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
