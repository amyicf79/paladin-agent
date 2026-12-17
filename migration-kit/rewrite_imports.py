#!/usr/bin/env python3
"""批量修正目录重组后失效的内部 import 路径。

默认 DRY RUN：只打印将要发生的替换，不写文件。
确认后加 --apply 真正改写。

覆盖两类：
  1. 顶层裸导入    import validator            -> from paladin.core import validator
  2. 模块级导入    from validator import X      -> from paladin.core.validator import X
  3. 子目录        from models.foo import X     -> from paladin.orchestration.models.foo import X
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APPLY = "--apply" in sys.argv

# 旧模块名（含原顶层目录）-> 新包路径
MODULE_MAP = {
    "app": "paladin",
    "cli": "paladin",
    "codegen": "paladin.core",
    "validator": "paladin.core",
    "repair": "paladin.core",
    "loader": "paladin.core",
    "trace": "paladin.core",
    "commander": "paladin.orchestration",
    "dispatcher": "paladin.orchestration",
    "models": "paladin.orchestration",
    "adapters": "paladin.orchestration",
    "entropy_budget": "paladin.gating",
    "metacognition_gate": "paladin.gating",
    "adaptive_epsilon": "paladin.gating",
    "cascade_scheduler": "paladin.gating",
    "experience_graph": "paladin.experience",
    "experience_store": "paladin.experience",
    "experience_market": "paladin.experience",
    "strategy_optimizer": "paladin.experience",
    "strategy_similarity": "paladin.experience",
    "reputation_tracker": "paladin.experience",
    "paladin_mcp_server": "paladin.integrations",
    "paladin_adapter": "paladin.integrations",
    "audit_web": "paladin.integrations",
}

# 只处理 paladin/ 与 benchmarks/ 下的源码，避免误改 shim 自身
SCAN_DIRS = [ROOT / "paladin", ROOT / "benchmarks"]

RE_FROM = re.compile(r"^(\s*)from\s+([a-zA-Z_]\w*)((?:\.[a-zA-Z_]\w*)*)\s+import\s+(.+)$", re.M)
RE_IMPORT = re.compile(r"^(\s*)import\s+([a-zA-Z_]\w*)(\s*(?:as\s+\w+\s*)?)$", re.M)


def rewrite(text: str) -> tuple[str, list[str]]:
    changes: list[str] = []

    def from_repl(m: re.Match) -> str:
        indent, head, tail, rest = m.group(1), m.group(2), m.group(3), m.group(4)
        if head not in MODULE_MAP:
            return m.group(0)
        new = f"{MODULE_MAP[head]}{tail}"
        line = f"{indent}from {new} import {rest}"
        changes.append(f"{m.group(0).strip()}  ->  {line.strip()}")
        return line

    def import_repl(m: re.Match) -> str:
        indent, head, suffix = m.group(1), m.group(2), m.group(3)
        if head not in MODULE_MAP:
            return m.group(0)
        line = f"{indent}from {MODULE_MAP[head]} import {head}{suffix}"
        changes.append(f"{m.group(0).strip()}  ->  {line.strip()}")
        return line

    out = RE_FROM.sub(from_repl, text)
    out = RE_IMPORT.sub(import_repl, out)
    return out, changes


def main() -> None:
    total = 0
    for d in SCAN_DIRS:
        if not d.exists():
            continue
        for path in d.rglob("*.py"):
            if path.name == "__init__.py":
                continue
            src = path.read_text(encoding="utf-8")
            new, changes = rewrite(src)
            if not changes:
                continue
            print(f"\n[{path.relative_to(ROOT)}]")
            for c in changes:
                print(f"  {c}")
            total += len(changes)
            if APPLY:
                path.write_text(new, encoding="utf-8")

    print(f"\n共 {total} 处替换。{'已写入' if APPLY else 'DRY RUN，未写文件；确认后加 --apply'}")


if __name__ == "__main__":
    main()
