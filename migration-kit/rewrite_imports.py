#!/usr/bin/env python3
"""批量修正目录重组后失效的内部 import 路径。

默认 DRY RUN：只打印将要发生的替换，不写文件。
确认后加 --apply 真正改写。

ROOT 上溯仓库根（paladin/ 或 validator.py 所在目录），扫描范围覆盖：
  重组前：根目录散落 .py + commander/dispatcher/models/adapters/
  重组后：paladin/** + benchmarks/**

规则：
  from [..]HEAD[.tail] import REST -> from <newpkg>.HEAD[.tail] import REST
  import HEAD [as alias]           -> from <newpkg> import HEAD [as alias]
  同包内相对导入（HEAD 不在 MODULE_MAP）保持不动；动态 import / 字符串路径不碰。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path


def find_project_root() -> Path:
    """与 tests/conftest.py 的 _find_project_root() 同逻辑。"""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "paladin").is_dir() or (parent / "validator.py").exists():
            return parent
    return here.parent.parent


ROOT = find_project_root()
APPLY = "--apply" in sys.argv

# 归属以根目录 __init__.py 的公开声明为准：
# 被 from paladin.X import 顶层声明的模块留在 paladin/ 顶层，保住公开 API 契约。
MODULE_MAP = {
    # 顶层（__init__.py 公开导出的路径契约 + 入口 + 配置）
    "app": "paladin",
    "cli": "paladin",
    "semantic_search": "paladin",
    "experience_graph": "paladin",
    "experience_store": "paladin",
    "strategy_optimizer": "paladin",
    "config": "paladin",
    # core：工具合成、校验、自修复、加载、轨迹
    "codegen": "paladin.core",
    "validator": "paladin.core",
    "repair": "paladin.core",
    "loader": "paladin.core",
    "trace": "paladin.core",
    # orchestration：编排、分发、模型、适配器 + Agent 协作
    "commander": "paladin.orchestration",
    "dispatcher": "paladin.orchestration",
    "models": "paladin.orchestration",
    "adapters": "paladin.orchestration",
    "agent_bid": "paladin.orchestration",
    "agent_registry": "paladin.orchestration",
    "market_scheduler": "paladin.orchestration",
    "multi_agent_arbiter": "paladin.orchestration",
    # gating：预算门控与调度策略
    "entropy_budget": "paladin.gating",
    "metacognition_gate": "paladin.gating",
    "adaptive_epsilon": "paladin.gating",
    "cascade_scheduler": "paladin.gating",
    "adaptive_governance": "paladin.gating",
    "env_classifier": "paladin.gating",
    "quality_gate": "paladin.gating",
    # experience：经验图谱、检索、策略与认知分区
    "experience_market": "paladin.experience",
    "strategy_similarity": "paladin.experience",
    "reputation_tracker": "paladin.experience",
    "cognitive_zone": "paladin.experience",
    "dual_path": "paladin.experience",
    "strategy_registry": "paladin.experience",
    # integrations：外部协议、适配与执行钩子
    "paladin_mcp_server": "paladin.integrations",
    "paladin_adapter": "paladin.integrations",
    "audit_web": "paladin.integrations",
    "openworker_executor": "paladin.integrations",
    "trinity_bus": "paladin.integrations",
    # benchmarks：与生产运行时解耦
    "simulation_benchmark": "benchmarks",
    "trinity_demo": "benchmarks",
}

EXCLUDE_DIRS = {".git", "migration-kit", "__pycache__", ".pytest_cache", "tests", ".benchmarks"}

# 捕获可选的前导点（相对导入），HEAD 与后续 .tail 分开
RE_FROM = re.compile(
    r"^(\s*)from\s+(\.+)?([a-zA-Z_]\w*)((?:\.[a-zA-Z_]\w*)*)\s+import\s+(.+)$", re.M
)
RE_IMPORT = re.compile(r"^(\s*)import\s+([a-zA-Z_]\w*)(\s*(?:as\s+\w+\s*)?)$", re.M)
# 已带 paladin. 前缀的旧扁平路径：from paladin.models.cache import cache
RE_PALADIN_FROM = re.compile(
    r"^(\s*)from\s+paladin((?:\.[A-Za-z_]\w*)+)\s+import\s+(.+)$", re.M
)
# 字符串形式的动态模块路径： "paladin.adapters.deepseek.DeepSeekAdapter"
RE_PALADIN_STR = re.compile(r"(['\"])(paladin(?:\.[A-Za-z_]\w*)+)\1")


def _remap_paladin_path(path: str) -> str | None:
    """把 paladin.<旧扁平模块>... 映射到重组后的完整路径；无需改返回 None。"""
    segs = path.split(".")
    if len(segs) < 2:
        return None
    head = segs[1]
    target = MODULE_MAP.get(head)
    if not target or target == "paladin":
        return None
    rest = ".".join(segs[2:])
    base = f"{target}.{head}"
    return f"{base}.{rest}" if rest else base


def rewrite(text: str) -> tuple[str, list[tuple[int, str, str]]]:
    """返回 (改写后文本, [(行号, 原行, 新行)])。"""
    changes: list[tuple[int, str, str]] = []

    def from_repl(m: re.Match) -> str:
        indent, _dots, head, tail, rest = m.groups()
        if head not in MODULE_MAP:
            return m.group(0)
        # 关键：补回 head 本身，避免 from models.foo -> paladin.orchestration.foo 丢模块名
        new = f"{MODULE_MAP[head]}.{head}{tail}"
        line = f"{indent}from {new} import {rest}"
        line_no = text[: m.start()].count("\n") + 1
        changes.append((line_no, m.group(0).strip(), line.strip()))
        return line

    def import_repl(m: re.Match) -> str:
        indent, head, suffix = m.groups()
        if head not in MODULE_MAP:
            return m.group(0)
        line = f"{indent}from {MODULE_MAP[head]} import {head}{suffix}"
        line_no = text[: m.start()].count("\n") + 1
        changes.append((line_no, m.group(0).strip(), line.strip()))
        return line

    def paladin_from_repl(m: re.Match) -> str:
        indent, tail, rest = m.groups()
        new_path = _remap_paladin_path("paladin" + tail)
        if not new_path:
            return m.group(0)
        line = f"{indent}from {new_path} import {rest}"
        line_no = text[: m.start()].count("\n") + 1
        changes.append((line_no, m.group(0).strip(), line.strip()))
        return line

    def paladin_str_repl(m: re.Match) -> str:
        quote, path = m.groups()
        new_path = _remap_paladin_path(path)
        if not new_path:
            return m.group(0)
        line = f"{quote}{new_path}{quote}"
        line_no = text[: m.start()].count("\n") + 1
        changes.append((line_no, m.group(0).strip(), line.strip()))
        return line

    out = RE_FROM.sub(from_repl, text)
    out = RE_IMPORT.sub(import_repl, out)
    out = RE_PALADIN_FROM.sub(paladin_from_repl, out)
    out = RE_PALADIN_STR.sub(paladin_str_repl, out)
    return out, changes


def rewrite_strings_only(text: str) -> tuple[str, list[tuple[int, str, str]]]:
    """只改字符串字面量里的动态模块路径（供 __init__.py 使用，保护其相对导入）。"""
    changes: list[tuple[int, str, str]] = []

    def paladin_str_repl(m: re.Match) -> str:
        quote, path = m.groups()
        new_path = _remap_paladin_path(path)
        if not new_path:
            return m.group(0)
        line = f"{quote}{new_path}{quote}"
        line_no = text[: m.start()].count("\n") + 1
        changes.append((line_no, m.group(0).strip(), line.strip()))
        return line

    out = RE_PALADIN_STR.sub(paladin_str_repl, text)
    return out, changes


def main() -> None:
    total = 0
    files_changed = 0
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        src = path.read_text(encoding="utf-8", errors="replace")
        if path.name == "__init__.py":
            # 只改字符串路径（如 adapters/__init__.py 的 _registry），
            # 不动 import 行，避免把 paladin/__init__.py 的相对导入改回绝对路径。
            new, changes = rewrite_strings_only(src)
        else:
            new, changes = rewrite(src)
        if not changes:
            continue
        files_changed += 1
        print(f"\n[{rel}]")
        for line_no, old, new_line in changes:
            print(f"  L{line_no}: {old}")
            print(f"       -> {new_line}")
        total += len(changes)
        if APPLY:
            path.write_text(new, encoding="utf-8")

    mode = "已写入" if APPLY else "DRY RUN，未写文件；确认后加 --apply"
    print(f"\n共 {total} 处替换，涉及 {files_changed} 个文件。{mode}")
    print(f"ROOT = {ROOT}")


if __name__ == "__main__":
    main()
