"""Paladin MCP Tools (v2, stdlib only) — 5 个核心工具的定义与实现。

闭环：recall_experience -> check_budget -> verify_code -> record_experience -> report_outcome

对草案入参schema的修正：
  * report_outcome 增加必填 `agent` —— 状态机靠「跨 Agent 独立复现」晋升，
    没有 agent 就永远无法从 QUARANTINE -> ACTIVE。
  * record_experience 的 evidence 一律清零 reproduction_count / reproduced_by，
    写入方不能自带「我复现过了」。
  * check_budget 的重复错误检测按 task_id 累积状态（原草案缺少状态载体）。
"""
from __future__ import annotations

import ast
import difflib
import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .capsule import (
    CapsuleStatus,
    EnvSignature,
    ExperienceCapsule,
    VerificationEvidence,
    normalize_error_signature,
)
from .store import CapsuleStore
from .budget_ledger import BudgetLedger
from paladin.gating.budget_bridge import metacognition_signal, store_health_signal

SANDBOX_VERSION = "paladin-sandbox/2.0"

INSTRUCTIONS = """Paladin v2 closed loop (follow strictly):
1. On any error or complex task -> call recall_experience first. If recommendation == "use_capsule", apply the patch; if "verify_before_use", re-verify before applying.
2. Before retrying or making an expensive LLM call -> call check_budget. If decision == "halt", stop and report; if "recall_first", call recall_experience; if "downgrade", switch to suggested_model_tier.
3. Before executing generated code -> call verify_code. It blocks both dangerous calls and hallucinated references (imports of modules / symbols that do not exist).
4. After applying a recalled capsule -> always call report_outcome (agent = your own name; outcome = success | failure | unsafe).
5. After solving a new non-trivial problem and verifying it -> call record_experience with the evidence returned by verify_code."""

# --------------------------------------------------------------------------- #
# Tool schemas (MCP tools/list format)
# --------------------------------------------------------------------------- #
_ENV_SCHEMA = {
    "type": "object",
    "description": "EnvSignature: current runtime fingerprint",
    "properties": {
        "os_name": {"type": "string", "description": "linux | darwin | windows | any"},
        "python_version": {"type": "string", "description": "major.minor, e.g. 3.12"},
        "runtime_mode": {"type": "string", "default": "stdlib"},
        "dependencies": {"type": "object", "additionalProperties": {"type": "string"}},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["os_name", "python_version"],
}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "recall_experience",
        "description": "召回高声誉经验胶囊。只返回 ACTIVE 且环境兼容的胶囊；poisoned/deprecated 永不返回。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "错误摘要或任务意图描述"},
                "error_signature": {"type": "string", "description": "标准化错误签名（可选，精确命中优先）"},
                "env": _ENV_SCHEMA,
                "min_reputation": {"type": "number", "default": 0.45, "minimum": 0, "maximum": 1},
                "top_k": {"type": "integer", "default": 3, "minimum": 1, "maximum": 10},
            },
            "required": ["query", "env"],
        },
    },
    {
        "name": "check_budget",
        "description": "预算与元认知门控。判断当前是在收敛还是发散死循环，返回 allow / downgrade / recall_first / halt；传 task_signature 时接入真实 MetacognitionGate.assess()，并附带 EntropyBudget 经验库健康度 store_health。按 task_id 累计真实 token 扣费账本（accounting），调用方不传 remaining_budget_tokens 时从账本推算剩余预算。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "当前会话/任务唯一 ID"},
                "action_type": {"type": "string", "enum": ["llm_call", "retry", "tool_exec", "explore"]},
                "attempt_count": {"type": "integer", "minimum": 1, "description": "当前已尝试次数（从 1 开始）"},
                "estimated_tokens": {"type": "integer", "minimum": 0},
                "actual_tokens": {"type": "integer", "minimum": 0, "description": "本次动作实际消耗的 token（调用完成后回传，用于真实扣费记账；可选）"},
                "last_error_signature": {"type": "string", "description": "上次失败的错误签名，用于检测原地打转"},
                "remaining_budget_tokens": {"type": "integer", "minimum": 0},
                "task_signature": {"type": "string", "description": "任务/动作意图描述（可选；传入后调用 MetacognitionGate.assess() 评估认知分区与置信度）"},
                "risk_level": {"type": "string", "enum": ["low", "normal", "high"], "default": "normal", "description": "任务风险等级，决定元认知门控所需置信度阈值"},
            },
            "required": ["task_id", "action_type", "attempt_count"],
        },
    },
    {
        "name": "verify_code",
        "description": "策略校验 + 受限执行。AST 拦截危险调用/越权路径，并做存在性核验（undefined_reference：导入的模块/符号在当前项目或环境中不存在，防 Agent 编造 API）；按需运行验证命令，产出可直接填入 capsule.evidence 的证据对象。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "待校验的 Python 代码（与 file_path 二选一）"},
                "file_path": {"type": "string", "description": "待校验文件路径"},
                "check_command": {"type": "string", "description": "验证命令，如 pytest tests/；需 allow_subprocess=true"},
                "policy": {
                    "type": "object",
                    "properties": {
                        "allow_network": {"type": "boolean", "default": False},
                        "allow_subprocess": {"type": "boolean", "default": False},
                        "allowed_paths": {"type": "array", "items": {"type": "string"}, "default": ["."]},
                        "timeout_sec": {"type": "integer", "default": 10, "minimum": 1, "maximum": 120},
                        "check_references": {"type": "boolean", "default": True, "description": "存在性核验：导入的模块与符号必须真实存在（undefined_reference）"},
                        "reference_roots": {"type": "array", "items": {"type": "string"}, "description": "额外的模块搜索根目录（默认 cwd、cwd/src、文件所在目录与 sys.path）"},
                    },
                },
            },
        },
    },
    {
        "name": "record_experience",
        "description": "写入经验胶囊。Quarantine-by-Default：缺有效 evidence 一律进隔离区；不可自带复现证据。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "trigger_pattern": {"type": "string"},
                "error_signature": {"type": "string"},
                "solution_summary": {"type": "string"},
                "solution_steps": {"type": "array", "items": {"type": "string"}},
                "patch_or_snippet": {"type": "string"},
                "env": _ENV_SCHEMA,
                "evidence": {"type": "object", "description": "verify_code 返回的 evidence 原样透传"},
                "source_agent": {"type": "string", "description": "如 claude-code / cursor / paladin"},
                "parent_id": {"type": "string", "description": "若为旧胶囊的升级版本，传旧 capsule_id"},
                "ttl_days": {"type": "integer", "default": 90},
            },
            "required": ["trigger_pattern", "solution_summary", "solution_steps", "env", "source_agent"],
        },
    },
    {
        "name": "report_outcome",
        "description": "回传胶囊复用结果（success / failure / unsafe），驱动非对称奖惩、毒化与 TTL。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "capsule_id": {"type": "string"},
                "outcome": {"type": "string", "enum": ["success", "failure", "unsafe"]},
                "agent": {"type": "string", "description": "回传结果的 Agent 名（用于判定跨 Agent 独立复现）"},
                "env_fingerprint": {"type": "string"},
                "notes": {"type": "string"},
                "token_saved": {"type": "integer", "minimum": 0},
            },
            "required": ["capsule_id", "outcome", "agent"],
        },
    },
]


def list_tools() -> List[Dict[str, Any]]:
    return TOOLS


def _audit_id(prefix: str, payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return f"{prefix}_{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------- #
# verify_code 静态策略检查
# --------------------------------------------------------------------------- #
_NETWORK_MODULES = {"socket", "ssl", "urllib", "urllib2", "urllib3", "http", "requests", "ftplib", "smtplib", "telnetlib", "xmlrpc", "aiohttp", "httpx"}
_PROC_MODULES = {"subprocess", "multiprocessing", "pty", "ctypes", "cffi"}
_BANNED_BUILTINS = {"eval", "exec", "compile", "__import__", "globals", "locals", "breakpoint"}
_BANNED_ATTRS = {
    "os": {"system", "popen", "execv", "execve", "execvp", "execl", "remove", "unlink", "rmdir", "removedirs", "kill", "fork", "chmod", "chown"},
    "shutil": {"rmtree", "move"},
    "sys": {"exit"},
}
_PROC_ATTRS = {"subprocess": {"run", "call", "check_call", "check_output", "Popen"}, "os": {"spawnl", "spawnv", "spawnvp", "spawnve"}, "multiprocessing": {"Process", "Pool"}}

# 字面量可判的「危险命令」首词黑名单：subprocess 只拦这些。合法命令（pytest/git/pip…）
# 与动态命令（参数是变量，静态无法判断）一律放行——符合三态「有明确反证才 blocked」。
_DANGEROUS_COMMANDS = {
    "rm", "del", "erase", "rd", "rmdir", "deltree",
    "format", "mkfs", "fdisk", "diskpart", "parted",
    "shutdown", "reboot", "halt", "poweroff",
    "taskkill", "kill", "pkill", "killall",
    "dd", "wmic", "reg", "sc",
}


def _command_first_token(arg: Any) -> Optional[str]:
    """从 subprocess 命令参数里提取首词（命令名，小写、去路径、去扩展名）。

    只能静态判定的字面量（字符串 / 字符串列表/元组）才返回；动态参数返回 None
    （调用方按 fail-open 放行）。
    """
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        parts = arg.value.split()
        if not parts:
            return None
        token = parts[0]
    elif isinstance(arg, (ast.List, ast.Tuple)):
        elts = list(arg.elts)
        if not elts or not isinstance(elts[0], ast.Constant) or not isinstance(elts[0].value, str):
            return None
        token = elts[0].value
    else:
        return None
    token = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".com", ".bat", ".cmd", ".sh"):
        if token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    return token


def _is_dangerous_subprocess(node: ast.Call) -> bool:
    """subprocess 调用是否「字面量危险命令」——有明确反证才拦。"""
    if not node.args:
        return False
    token = _command_first_token(node.args[0])
    return token is not None and token in _DANGEROUS_COMMANDS


def _is_under(path: Path, roots: List[Path]) -> bool:
    try:
        rp = path.resolve()
        return any(rp == r or r in rp.parents for r in roots)
    except OSError:
        return False


def _scan_policy(
    code: str, policy: Dict[str, Any], cwd: Path, file_path: Optional[Path] = None
) -> List[str]:
    """返回 violations 列表（空 = 通过）。"""
    allow_network = bool(policy.get("allow_network", False))
    allow_subprocess = bool(policy.get("allow_subprocess", False))
    allowed_paths = [Path(p) for p in (policy.get("allowed_paths") or ["."])]
    allowed_roots = [(cwd / p).resolve() if not Path(p).is_absolute() else Path(p).resolve() for p in allowed_paths]

    violations: List[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"SyntaxError: {e.msg} (line {e.lineno})"]

    # 别名追踪：防 `import os as o; o.system()` / `from os import system as s; s()` 绕过
    module_aliases: Dict[str, str] = {}
    attr_imports: Dict[str, tuple] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    module_aliases[alias.asname] = alias.name
                else:
                    root0 = alias.name.split(".")[0]
                    module_aliases[root0] = root0
        elif isinstance(node, ast.ImportFrom):
            root0 = (node.module or "").split(".")[0]
            for alias in node.names:
                if alias.name != "*":
                    attr_imports[alias.asname or alias.name] = (root0, alias.name)

    def _real_module(name: Optional[str]) -> Optional[str]:
        if name is None:
            return None
        return module_aliases.get(name, name)

    for node in ast.walk(tree):
        # import 检查
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in _NETWORK_MODULES and not allow_network:
                    violations.append(f"network module import blocked: {alias.name}")
                if root in _PROC_MODULES and root != "subprocess" and not allow_subprocess:
                    violations.append(f"process/ffi module import blocked: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in _NETWORK_MODULES and not allow_network:
                violations.append(f"network module import blocked: {node.module}")
            if root in _PROC_MODULES and root != "subprocess" and not allow_subprocess:
                violations.append(f"process/ffi module import blocked: {node.module}")
        # 危险调用
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in _BANNED_BUILTINS:
                violations.append(f"dangerous builtin call blocked: {fn.id}()")
            elif isinstance(fn, ast.Name) and fn.id in attr_imports:
                # from os import system as s; s(...)
                mod, attr = attr_imports[fn.id]
                if attr in _BANNED_ATTRS.get(mod, ()):
                    violations.append(f"dangerous call blocked: {mod}.{attr}() (imported as {fn.id})")
                elif attr in _PROC_ATTRS.get(mod, ()) and not allow_subprocess and _is_dangerous_subprocess(node):
                    violations.append(f"dangerous command blocked: {mod}.{attr}(...) (imported as {fn.id})")
            elif isinstance(fn, ast.Attribute):
                base = fn.value.id if isinstance(fn.value, ast.Name) else None
                real_base = _real_module(base)
                if real_base and fn.attr in _BANNED_ATTRS.get(real_base, ()):
                    violations.append(f"dangerous call blocked: {real_base}.{fn.attr}()")
                elif real_base and fn.attr in _PROC_ATTRS.get(real_base, ()) and not allow_subprocess and _is_dangerous_subprocess(node):
                    violations.append(f"dangerous command blocked: {real_base}.{fn.attr}(...)")
            # getattr(os, "system")(...) 绕过
            if (
                isinstance(fn, ast.Name) and fn.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)
            ):
                real_base = _real_module(node.args[0].id)
                attr = node.args[1].value
                if real_base and attr in _BANNED_ATTRS.get(real_base, ()):
                    violations.append(f"dangerous call blocked: getattr({real_base}, {attr!r})")
                elif real_base and attr in _PROC_ATTRS.get(real_base, ()) and not allow_subprocess:
                    violations.append(f"process call blocked: getattr({real_base}, {attr!r})")
            # open() 路径越界（仅字面量可判）
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if name == "open" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                target = Path(node.args[0].value)
                if not target.is_absolute():
                    target = cwd / target
                if not _is_under(target, allowed_roots):
                    violations.append(f"path outside allowed roots: {node.args[0].value}")
            if name in ("Path",) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                pass
    # 存在性核验（防幻觉）：导入的模块/符号必须真实存在
    if policy.get("check_references", True):
        violations.extend(_check_references(tree, policy=policy, cwd=cwd, file_path=file_path))
    # 去重保序
    seen = set()
    return [v for v in violations if not (v in seen or seen.add(v))]


# --------------------------------------------------------------------------- #
# 存在性核验（undefined_reference）—— 针对 Agent 编造 API / 路径的幻觉
# --------------------------------------------------------------------------- #
def _dedupe_existing_dirs(paths: List[Path]) -> List[Path]:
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


def _reference_roots(
    policy: Dict[str, Any], cwd: Path, file_path: Optional[Path]
) -> List[Path]:
    candidates: List[Path] = []
    for raw in policy.get("reference_roots") or []:
        p = Path(str(raw))
        candidates.append(p if p.is_absolute() else cwd / p)
    candidates.extend([cwd, cwd / "src"])
    if file_path is not None:
        candidates.append(file_path.parent)
    candidates.extend(Path(p) for p in sys.path if p)
    return _dedupe_existing_dirs(candidates)


_SKIP_WALK_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "build", "dist", ".tox", ".idea", ".vscode",
}


def _suggestion_project_roots(
    policy: Dict[str, Any], cwd: Path, file_path: Optional[Path]
) -> List[Path]:
    """仅项目根（不含 sys.path），用于「did you mean」候选，避免扫描标准库。"""
    candidates: List[Path] = [cwd, cwd / "src"]
    if file_path is not None:
        candidates.append(file_path.parent)
    for raw in policy.get("reference_roots") or []:
        p = Path(str(raw))
        candidates.append(p if p.is_absolute() else cwd / p)
    return _dedupe_existing_dirs(candidates)


def _attribute_roots(
    policy: Dict[str, Any], cwd: Path, file_path: Optional[Path]
) -> List[Path]:
    """属性级核验的搜索根：项目目录 + 非第三方库的 sys.path 目录。

    与 _reference_roots 的区别：排除 site-packages / dist-packages（第三方库动态特性多，
    属性级核验对它们误报风险高）；保留 PYTHONPATH 引入的项目包（如 paladin-agent-repo）
    与标准库目录，让「Agent 编造项目内 API」能被定位到源码。
    """
    candidates: List[Path] = []
    for raw in policy.get("reference_roots") or []:
        p = Path(str(raw))
        candidates.append(p if p.is_absolute() else cwd / p)
    candidates.extend([cwd, cwd / "src"])
    if file_path is not None:
        candidates.append(file_path.parent)
    for p in sys.path:
        if not p:
            continue
        sp = Path(p)
        parts_l = [x.lower() for x in sp.parts]
        if "site-packages" in parts_l or "dist-packages" in parts_l:
            continue
        candidates.append(sp)
    return _dedupe_existing_dirs(candidates)


def _iter_repo_modules(roots: List[Path], limit: int = 1500):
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


def _suggest_suffix(target: str, candidates: List[str]) -> str:
    matches = _close_matches(target, candidates)
    if not matches:
        return ""
    return " (did you mean: " + ", ".join(repr(m) for m in matches) + "?)"


def _locate_module(module: str, roots: List[Path]) -> Optional[Path]:
    """按文件系统静态定位模块（不执行任何代码），返回 .py 文件或包目录。"""
    if not module:
        return None
    parts = module.split(".")
    for root in roots:
        base = root.joinpath(*parts)
        if base.is_dir():
            init = base / "__init__.py"
            return init if init.is_file() else base  # 命名空间包返回目录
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
        except Exception:  # noqa: BLE001
            return False
    # 本地已找到 root 包、但指定子模块不存在 => 明确缺失（如 paladin.entropy_budget）
    if _locate_module(root, roots) is not None:
        return False
    try:
        return importlib.util.find_spec(module) is not None
    except Exception:  # noqa: BLE001
        return False


def _collect_exported_names(body: List[ast.stmt], names: set) -> bool:
    """收集模块顶层（含 if/try/with 块内）定义的名字；遇到动态导出返回 False。"""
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
    """返回模块顶层可静态确认的导出名；无法判定（非 .py / 动态导出 / 命名空间包）返回 None。"""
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
        source = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError):
        return None
    names: set = set()
    if not _collect_exported_names(tree.body, names):
        return None
    return names


def _resolve_from_module(
    node: ast.ImportFrom, cwd: Path, file_path: Optional[Path]
) -> Optional[str]:
    """返回 ImportFrom 的绝对模块名；无法静态解析（相对导入且无文件上下文）返回 None。"""
    if node.level == 0:
        return node.module or ""
    if file_path is None:
        return None
    pkg_dir = file_path.resolve().parent
    for _ in range(node.level - 1):
        pkg_dir = pkg_dir.parent
    try:
        rel = pkg_dir.relative_to(cwd.resolve())
    except ValueError:
        return None
    base = ".".join(rel.parts)
    if node.module:
        return f"{base}.{node.module}" if base else node.module
    return base


def _read_module_source(module: str, roots: List[Path]) -> Optional[str]:
    """静态读取模块源码（不执行任何代码），供类成员收集用。"""
    path = _locate_module(module, roots)
    if path is None:
        return None
    if path.is_dir():
        path = path / "__init__.py"
        if not path.is_file():
            return None
    if path.suffix not in (".py", ".pyw"):
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _find_classdef(tree: ast.AST, class_name: str) -> Optional[ast.ClassDef]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return node
    return None


def _class_has_dynamic_attr(node: ast.ClassDef) -> bool:
    for stmt in node.body:
        if isinstance(stmt, ast.FunctionDef) and stmt.name in ("__getattr__", "__getattribute__"):
            return True
    return False


def _class_base_names(node: ast.ClassDef) -> List[Optional[str]]:
    """基类里可同模块静态追踪的名字；无法追踪的用 None（保守 unknown_base）。"""
    bases: List[Optional[str]] = []
    for b in node.bases:
        bases.append(b.id if isinstance(b, ast.Name) else None)
    return bases


def _collect_class_members(
    module: str,
    class_name: str,
    roots: List[Path],
    cache: Optional[Dict[tuple, Any]] = None,
    visiting: Optional[set] = None,
) -> Optional[tuple]:
    """收集类的可静态确认成员（方法 + 类变量 + dataclass 字段 + __init__ 实例属性）。

    返回 (members:set, dynamic:bool, unknown_base:bool)；
    None = 无法静态解析（非 .py / 找不到类定义）。
    dynamic=True = 有 __getattr__/__getattribute__，属性动态，调用方应跳过。
    unknown_base=True = 有无法追踪的基类，属性可能来自外部，调用方对「不存在」应降级。
    """
    cache = cache if cache is not None else {}
    visiting = visiting if visiting is not None else set()
    key = (module, class_name)
    if key in cache:
        return cache[key]
    if key in visiting:
        return (set(), False, True)  # 循环继承：保守标记 unknown_base
    visiting.add(key)

    src = _read_module_source(module, roots)
    if src is None:
        visiting.discard(key)
        return None
    try:
        tree = ast.parse(src)
    except SyntaxError:
        visiting.discard(key)
        return None
    node = _find_classdef(tree, class_name)
    if node is None:
        visiting.discard(key)
        return None

    members: set = set()
    unknown_base = False
    for base in _class_base_names(node):
        if base is None:
            unknown_base = True
            continue
        bres = _collect_class_members(module, base, roots, cache, visiting)
        if bres is None:
            unknown_base = True
        else:
            bmembers, _bdyn, bunk = bres
            members |= bmembers
            unknown_base = unknown_base or bunk

    for stmt in node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            members.add(stmt.name)
            if stmt.name == "__init__":
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Assign):
                        for t in sub.targets:
                            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                                members.add(t.attr)
                    elif isinstance(sub, ast.AnnAssign):
                        t = sub.target
                        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                            members.add(t.attr)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name):
                members.add(stmt.target.id)
        elif isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name):
                    members.add(t.id)

    result = (members, _class_has_dynamic_attr(node), unknown_base)
    visiting.discard(key)
    cache[key] = result
    return result


def _check_attribute_references(tree: ast.AST, roots: List[Path]) -> List[str]:
    """属性级存在性核验：已知类绑定上的属性/方法访问必须真实存在。

    覆盖：Class.method() / Class.attr（import 绑定）与 var.method() / var.attr（构造绑定）。
    保守 fail-open：动态属性、外部基类、重赋值遮蔽、无法静态解析一律跳过。
    """
    class_bindings: Dict[str, tuple] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for a in node.names:
                if a.name != "*":
                    class_bindings[a.asname or a.name] = (mod, a.name)

    unstable: set = set()
    constructed: Dict[str, tuple] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                n = node.targets[0].id
                v = node.value
                if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in class_bindings:
                    constructed[n] = class_bindings[v.func.id]
                    continue
                if isinstance(v, ast.Name) and v.id in class_bindings:
                    constructed[n] = class_bindings[v.id]
                    continue
            for t in node.targets:
                for sub in ast.walk(t):
                    if isinstance(sub, ast.Name):
                        unstable.add(sub.id)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name):
                n = node.target.id
                v = node.value
                if v is not None and isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in class_bindings:
                    constructed[n] = class_bindings[v.func.id]
                elif v is not None and isinstance(v, ast.Name) and v.id in class_bindings:
                    constructed[n] = class_bindings[v.id]
                elif v is not None:
                    unstable.add(n)
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name):
                unstable.add(node.target.id)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            for sub in ast.walk(node.target):
                if isinstance(sub, ast.Name):
                    unstable.add(sub.id)

    for n in unstable:
        constructed.pop(n, None)
        class_bindings.pop(n, None)
    class_bindings.update(constructed)

    violations: List[str] = []
    checked: set = set()
    members_cache: Dict[tuple, Any] = {}

    def _members(mod: str, cls: str) -> Any:
        if (mod, cls) not in members_cache:
            members_cache[(mod, cls)] = _collect_class_members(mod, cls, roots)
        return members_cache[(mod, cls)]

    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if not isinstance(node.value, ast.Name):
            continue
        name = node.value.id
        if name not in class_bindings:
            continue
        mod, cls = class_bindings[name]
        attr = node.attr
        if attr.startswith("__") and attr.endswith("__"):
            continue
        key = (mod, cls, attr)
        if key in checked:
            continue
        checked.add(key)
        res = _members(mod, cls)
        if res is None:
            continue
        members, dynamic, unknown_base = res
        if dynamic or unknown_base or attr in members:
            continue
        suggestion = _suggest_suffix(attr, sorted(m for m in members if not m.startswith("__")))
        violations.append(
            f"undefined_reference: class '{mod}.{cls}' has no attribute/method '{attr}'" + suggestion
        )
    return violations


def _check_references(
    tree: ast.AST,
    *,
    policy: Dict[str, Any],
    cwd: Path,
    file_path: Optional[Path],
) -> List[str]:
    roots = _reference_roots(policy, cwd, file_path)
    violations: List[str] = []
    export_cache: Dict[str, Optional[set]] = {}
    suggestion_roots = _suggestion_project_roots(policy, cwd, file_path)
    module_pool: Optional[List[str]] = None

    def _exported(module: str) -> Optional[set]:
        if module not in export_cache:
            export_cache[module] = _module_exported_names(module, roots)
        return export_cache[module]

    def _module_suggest(module: str) -> str:
        nonlocal module_pool
        if module_pool is None:
            module_pool = list(_iter_repo_modules(suggestion_roots))
        return _suggest_suffix(module, module_pool)

    def _symbol_suggest(symbol: str, exported: set) -> str:
        return _suggest_suffix(
            symbol, sorted(n for n in exported if not n.startswith("__"))
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _module_exists(alias.name, roots):
                    violations.append(
                        f"undefined_reference: module '{alias.name}' not found "
                        f"(imported as {alias.asname or alias.name})"
                        + _module_suggest(alias.name)
                    )
        elif isinstance(node, ast.ImportFrom):
            module = _resolve_from_module(node, cwd, file_path)
            if not module:  # 相对导入无法解析，跳过而非误报
                continue
            if not _module_exists(module, roots):
                violations.append(
                    f"undefined_reference: module '{module}' not found "
                    f"(from {'.' * node.level}{node.module or ''} import ...)"
                    + _module_suggest(module)
                )
                continue
            if module == "__future__":
                continue
            exported = _exported(module)
            if exported is None:
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                if alias.name in exported:
                    continue
                # `from pkg import submodule` 是合法的
                if _module_exists(f"{module}.{alias.name}", roots):
                    continue
                violations.append(
                    f"undefined_reference: module '{module}' has no symbol '{alias.name}'"
                    + _symbol_suggest(alias.name, exported)
                )
    # 属性级核验：已知类/实例绑定上的方法·字段访问必须真实存在（防编造 API）
    violations.extend(_check_attribute_references(tree, _attribute_roots(policy, cwd, file_path)))
    return violations


# --------------------------------------------------------------------------- #
# 工具实现
# --------------------------------------------------------------------------- #
class PaladinTools:
    """持有 store 与门控状态；process-global 单例由 mcp_server 负责。"""

    def __init__(self, store: CapsuleStore, max_retries: int = 3, cwd: Optional[str] = None):
        self.store = store
        self.max_retries = max_retries
        self.cwd = Path(cwd or os.getcwd())
        self._tasks: Dict[str, List[str]] = {}   # task_id -> 历史 error_signature
        self._ledger = BudgetLedger(self.store.path)  # task_id -> 真实扣费账本

    # -- 1) recall_experience --------------------------------------------- #
    def recall_experience(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query", "")).strip()
        if not query:
            return {"error": "query is required"}
        env_raw = args.get("env") or {}
        if not env_raw.get("os_name") or not env_raw.get("python_version"):
            return {"error": "env.os_name and env.python_version are required"}
        env = EnvSignature.from_dict(env_raw)
        min_rep = float(args.get("min_reputation", 0.45))
        top_k = int(args.get("top_k", 3))
        sig = str(args.get("error_signature", ""))

        hits = self.store.recall(
            query=query, error_signature=sig, env=env,
            min_reputation=min_rep, top_k=top_k,
        )
        capsules = []
        exact_any = False
        for score, c in hits:
            tier = c.env.compat(env)
            if tier == "exact":
                exact_any = True
            ev = c.evidence
            capsules.append({
                "capsule_id": c.capsule_id,
                "score": score,
                "reputation_score": c.reputation.effective_score(None, c.half_life_days),
                "status": c.status.value,
                "env_warning": None if tier == "exact" else f"env_compat={tier}",
                "solution_summary": c.solution_summary,
                "solution_steps": list(c.solution_steps),
                "patch_or_snippet": c.patch_or_snippet,
                "evidence_summary": ev.stdout_summary if ev else "",
            })
        if not capsules:
            rec = "no_match"
        elif exact_any and capsules[0]["score"] >= 0.5:
            rec = "use_capsule"
        else:
            rec = "verify_before_use"
        return {"matched": bool(capsules), "exact_env_match": exact_any, "capsules": capsules, "recommendation": rec}

    # -- 2) check_budget --------------------------------------------------- #
    def check_budget(self, args: Dict[str, Any]) -> Dict[str, Any]:
        task_id = str(args.get("task_id", "")).strip()
        action = str(args.get("action_type", "")).strip()
        if not task_id or action not in ("llm_call", "retry", "tool_exec", "explore"):
            return {"error": "task_id and valid action_type are required"}

        # 严格入参校验：拒绝 bool / 非整数 / 负数 / 非法风险等级
        def _int_arg(name: str, default: Any, minimum: Optional[int] = None) -> Optional[int]:
            raw = args.get(name, default)
            if isinstance(raw, bool):
                return None
            try:
                val = int(raw)
            except (TypeError, ValueError):
                return None
            if minimum is not None and val < minimum:
                return None
            return val

        attempt = _int_arg("attempt_count", 1, minimum=1)
        if attempt is None:
            return {"error": "attempt_count must be an integer >= 1"}
        est = _int_arg("estimated_tokens", 0, minimum=0)
        if est is None:
            return {"error": "estimated_tokens must be an integer >= 0"}
        actual = _int_arg("actual_tokens", 0, minimum=0)
        if actual is None:
            return {"error": "actual_tokens must be an integer >= 0"}
        remaining = None
        budget_source: Optional[str] = None
        if args.get("remaining_budget_tokens") is not None:
            remaining = _int_arg("remaining_budget_tokens", 0, minimum=0)
            if remaining is None:
                return {"error": "remaining_budget_tokens must be an integer >= 0"}
            budget_source = "caller"
        else:
            # 调用方未传预算时，从账本续读上次快照：预算不因调用方忘传而失效。
            remaining = self._ledger.remaining(task_id)
            if remaining is not None:
                budget_source = "ledger"

        risk_level = str(args.get("risk_level", "normal") or "normal").strip().lower()
        if risk_level not in ("low", "normal", "high"):
            return {"error": "risk_level must be one of low | normal | high"}
        raw_signature = args.get("task_signature", "")
        if raw_signature is not None and not isinstance(raw_signature, str):
            return {"error": "task_signature must be a string"}
        task_signature = (raw_signature or "").strip()[:500]
        sig = str(args.get("last_error_signature", ""))

        hist = self._tasks.setdefault(task_id, [])
        # repeats = 本次之前已经连续出现过的同签名次数（不含本次）
        repeats = 0
        if sig:
            for prev in reversed(hist):
                if prev == sig:
                    repeats += 1
                else:
                    break
            hist.append(sig)
        streak = repeats + 1 if sig else 0

        entropy = round(min(1.0, 0.15 + 0.2 * streak + 0.06 * attempt + (0.1 if est > 0 else 0.0)), 3)
        budget_left = None
        if remaining is not None:
            budget_left = max(0, remaining - est)

        if remaining is not None and est > remaining:
            decision, reason, tier = "halt", f"预估 {est} tokens 超出剩余预算 {remaining}。", "none"
        elif repeats >= 2:
            decision, reason, tier = "halt", f"同一 error_signature 连续 {streak} 次无进展，判定发散，停止盲目重试。", "none"
        elif repeats == 1 and attempt >= 2 and sig:
            decision, reason, tier = "recall_first", "上次已报同一错误，先 recall_experience 再决定是否重试。", "none"
        elif attempt > self.max_retries:
            decision, reason, tier = "halt", f"尝试次数 {attempt} 超过上限 {self.max_retries}，建议换策略或上报。", "none"
        elif remaining is not None and remaining > 0 and est > remaining * 0.5:
            decision, reason, tier = "downgrade", "本次预估消耗超过剩余预算一半，降级到 small 档模型。", "small"
        elif attempt >= 3 or action == "retry":
            decision, reason, tier = "downgrade", "已多次尝试，优先用便宜档位试探。", "small"
        else:
            decision, reason, tier = "allow", "预算与尝试次数在正常范围。", ("reasoning" if action == "explore" else "standard")

        # -- 核心模块信号：MetacognitionGate（任务级）+ EntropyBudget（库级） -- #
        degraded: List[str] = []
        gate_signal: Optional[Dict[str, Any]] = None
        if task_signature:
            gate_signal = metacognition_signal(str(self.store.path), task_signature, risk_level)
            if not gate_signal.get("available"):
                degraded.append("metacognition_gate: " + str(gate_signal.get("error", "unavailable")))
        store_health = store_health_signal(str(self.store.path))
        if not store_health.get("available"):
            degraded.append("entropy_budget: " + str(store_health.get("error", "unavailable")))

        # 元认知门控否决（如缺失区且覆盖不足）且已进入第 2 次尝试：
        # 把 allow/downgrade 升级为 recall_first —— 先召回经验，再决定是否继续花预算。
        # 预算耗尽 / 连续同错 / 超上限等硬熔断仍优先。
        if (
            gate_signal
            and gate_signal.get("available")
            and not gate_signal.get("allow")
            and attempt >= 2
            and action in ("retry", "llm_call", "tool_exec")
            and decision in ("allow", "downgrade")
        ):
            decision = "recall_first"
            reason = (
                f"元认知门控置信度不足（zone={gate_signal.get('zone')}，"
                f"confidence={gate_signal.get('confidence')}，risk={risk_level}）"
                "→ 先 recall_experience 再决定是否继续。"
            )
            tier = "none"

        # -- 真实扣费记账：累计估/实消耗、续读剩余预算、落盘（失败不阻断决策） -- #
        accounting = self._ledger.record(
            task_id,
            action=action,
            estimated_tokens=est,
            remaining=remaining,
            actual_tokens=actual,
            decision=decision,
        )

        payload: Dict[str, Any] = {
            "decision": decision,
            "reason": reason,
            "entropy_score": entropy,
            "suggested_model_tier": tier,
            "max_retries_left": max(0, self.max_retries - attempt),
            "budget_left_tokens": budget_left,
            "budget_source": budget_source,
            "accounting": accounting,
            "store_health": store_health,
            "audit_id": _audit_id("gate", [task_id, action, attempt, sig, decision]),
        }
        if gate_signal is not None:
            payload["metacognition"] = gate_signal
        if degraded:
            payload["degraded"] = degraded
        return payload

    # -- 3) verify_code ---------------------------------------------------- #
    @staticmethod
    def _trace_verify(verifier: str, subject: str, verdict: str, violations: List[str], detail: str = "") -> None:
        """旁路留痕：轨迹写盘失败绝不影响核验结论。"""
        try:
            from paladin.verification.trace_log import record as record_trace
            record_trace(verifier, subject, verdict, len(violations), detail=detail)
        except Exception:
            pass

    def verify_code(self, args: Dict[str, Any]) -> Dict[str, Any]:
        code = args.get("code")
        file_path = args.get("file_path")
        if code is None and file_path is None:
            self._trace_verify("verify_code", "<no-input>", "unverified", [], "missing code and file_path")
            return {"error": "code or file_path is required"}
        policy = dict(args.get("policy") or {})
        allow_subprocess = bool(policy.get("allow_subprocess", False))
        timeout_sec = int(policy.get("timeout_sec", 10))
        cwd = self.cwd

        resolved_path: Optional[Path] = None
        if file_path is not None:
            resolved_path = Path(str(file_path))
            if not resolved_path.is_absolute():
                resolved_path = cwd / resolved_path
        if code is None:
            try:
                code = resolved_path.read_text(encoding="utf-8")  # type: ignore[union-attr]
            except OSError as e:
                self._trace_verify("verify_code", str(resolved_path), "unverified", [], f"cannot read file: {e}")
                return {"error": f"cannot read file: {e}"}
        code = str(code)

        violations = _scan_policy(code, policy, cwd, file_path=resolved_path)
        policy_ok = not violations
        check_command = str(args.get("check_command") or "").strip()

        passed = policy_ok
        exec_ms = 0
        stdout_summary = ""
        if policy_ok and check_command:
            if not allow_subprocess:
                violations.append("check_command requires policy.allow_subprocess=true")
                policy_ok = False
                passed = False
            else:
                t0 = time.perf_counter()
                try:
                    # Windows 下 posix 拆分会把 C:\... 的反斜杠吃掉，路径带空格也必须保引号
                    argv = shlex.split(check_command, posix=(os.name != "nt"))
                    argv = [a[1:-1] if len(a) >= 2 and a[0] == a[-1] and a[0] in "\"'" else a for a in argv]
                    proc = subprocess.run(
                        argv, cwd=str(cwd),
                        capture_output=True, text=True, timeout=timeout_sec,
                    )
                    exec_ms = int((time.perf_counter() - t0) * 1000)
                    out = (proc.stdout or "") + (proc.stderr or "")
                    stdout_summary = out.strip().splitlines()[-1][:500] if out.strip() else ""
                    passed = proc.returncode == 0
                    if not passed and not stdout_summary:
                        stdout_summary = f"exit code {proc.returncode}"
                except subprocess.TimeoutExpired:
                    exec_ms = int((time.perf_counter() - t0) * 1000)
                    violations.append(f"check_command timeout after {timeout_sec}s")
                    passed = False
                    stdout_summary = "timeout"
                except OSError as e:
                    violations.append(f"check_command failed to start: {e}")
                    passed = False

        evidence = {
            "passed": passed,
            "validator_version": SANDBOX_VERSION,
            "command_or_check": check_command or "ast_policy",
            "stdout_summary": stdout_summary or ("policy_ok" if passed else "; ".join(violations)[:500]),
            "exec_ms": exec_ms,
            "verified_at": _now_iso(),
            "sandbox_policy_passed": policy_ok,
            "reproduction_count": 0,
            "reproduced_by": [],
        }
        result = {
            "passed": passed,
            "sandbox_policy_passed": policy_ok,
            "violations": violations,
            "evidence": evidence,
            "audit_id": _audit_id("sbx", [code[:80], check_command, violations]),
        }
        subject = str(resolved_path) if resolved_path is not None else "<inline>"
        verdict = "verified" if passed else "blocked"
        self._trace_verify("verify_code", subject, verdict, violations, check_command or "ast_policy")
        return result

    # -- 4) record_experience ---------------------------------------------- #
    def record_experience(self, args: Dict[str, Any]) -> Dict[str, Any]:
        trigger = str(args.get("trigger_pattern", "")).strip()
        summary = str(args.get("solution_summary", "")).strip()
        steps = args.get("solution_steps")
        env_raw = args.get("env")
        source = str(args.get("source_agent", "")).strip()
        if not trigger or not summary or not isinstance(steps, list) or not steps or not isinstance(env_raw, dict) or not source:
            return {"error": "trigger_pattern, solution_summary, solution_steps, env, source_agent are required"}

        env = EnvSignature.from_dict(env_raw)
        ev_raw = args.get("evidence")
        evidence: Optional[VerificationEvidence] = None
        if isinstance(ev_raw, dict):
            ev = VerificationEvidence.from_dict(ev_raw)
            # 写入方不得自带复现证据
            ev.reproduction_count = 0
            ev.reproduced_by = []
            evidence = ev

        sig = str(args.get("error_signature", ""))

        parent_id = args.get("parent_id")
        parent = self.store.get(parent_id) if parent_id else None
        if parent_id and parent is None:
            return {"error": f"parent capsule not found: {parent_id}"}

        if parent is not None:
            child = parent.new_version(
                trigger_pattern=trigger,
                error_signature=sig or parent.error_signature,
                solution_summary=summary,
                solution_steps=[str(s) for s in steps],
                patch_or_snippet=str(args.get("patch_or_snippet", "")),
                env=env,
                evidence=evidence,
                source_agent=source,
                ttl_days=int(args.get("ttl_days", parent.ttl_days)),
            )
            child.evaluate_status()
            self.store.save(parent)
            self.store.save(child)
        else:
            child = ExperienceCapsule(
                trigger_pattern=trigger,
                error_signature=sig,
                solution_summary=summary,
                solution_steps=[str(s) for s in steps],
                patch_or_snippet=str(args.get("patch_or_snippet", "")),
                env=env,
                evidence=evidence,
                source_agent=source,
                ttl_days=int(args.get("ttl_days", 90)),
            )
            child.evaluate_status()
            existing = self.store.get(child.capsule_id)
            if existing is not None:
                return {
                    "capsule_id": existing.capsule_id,
                    "status": existing.status.value,
                    "initial_reputation": existing.reputation.effective_score(),
                    "env_fingerprint": existing.env.fingerprint(),
                    "message": "胶囊已存在，未重复写入；如需更新请传 parent_id 派生新版本。",
                }
            self.store.save(child)

        return {
            "capsule_id": child.capsule_id,
            "status": child.status.value,
            "initial_reputation": child.reputation.score,
            "env_fingerprint": child.env.fingerprint(),
            "message": "已写入隔离区；另一 Agent 复现成功并调用 report_outcome(success, agent=...) 后才会晋升 active。",
        }

    # -- 5) report_outcome ------------------------------------------------- #
    def report_outcome(self, args: Dict[str, Any]) -> Dict[str, Any]:
        capsule_id = str(args.get("capsule_id", "")).strip()
        outcome = str(args.get("outcome", "")).strip()
        agent = str(args.get("agent", "")).strip()
        if not capsule_id or outcome not in ("success", "failure", "unsafe") or not agent:
            return {"error": "capsule_id, outcome (success|failure|unsafe), agent are required"}

        c = self.store.get(capsule_id)
        if c is None:
            return {"error": f"capsule not found: {capsule_id}"}

        prev = c.status
        new = c.record_outcome(outcome, agent=agent)
        notes = args.get("notes")
        token_saved = args.get("token_saved")
        if notes or token_saved:
            c.history.append({
                "at": _now_iso(), "event": "outcome_note",
                "detail": {"notes": str(notes or ""), "token_saved": int(token_saved or 0)},
            })
        self.store.save(c)

        if new == CapsuleStatus.POISONED:
            action = "quarantined_and_blocked"
        elif prev != CapsuleStatus.ACTIVE and new == CapsuleStatus.ACTIVE:
            action = "promoted"
        elif prev != CapsuleStatus.QUARANTINE and new == CapsuleStatus.QUARANTINE:
            action = "demoted_to_quarantine"
        else:
            action = "score_updated"

        return {
            "capsule_id": c.capsule_id,
            "previous_status": prev.value,
            "new_status": new.value,
            "new_reputation_score": c.reputation.score,
            "consecutive_failures": c.reputation.consecutive_failures,
            "action_taken": action,
        }

    # -- dispatch ---------------------------------------------------------- #
    def dispatch(self, name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        handlers = {
            "recall_experience": self.recall_experience,
            "check_budget": self.check_budget,
            "verify_code": self.verify_code,
            "record_experience": self.record_experience,
            "report_outcome": self.report_outcome,
        }
        fn = handlers.get(name)
        if fn is None:
            return {"error": f"unknown tool: {name}"}
        try:
            return fn(dict(args or {}))
        except Exception as e:  # noqa: BLE001
            return {"error": f"{type(e).__name__}: {e}"}
