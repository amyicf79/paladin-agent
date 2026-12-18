#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Paladin 防幻觉 Skill 一键接入（L1 内化层，零人确认、零第三方依赖）。

默认做三件事，全部幂等，可安全重复运行：
  1. 把 Skill 脚本安装到 WorkBuddy 用户级 skills 目录（默认 ~/.workbuddy/skills/）。
  2. 把「证据反射」纪律段写入 SOUL.md（默认当前用户的 SOUL.md），插在指定锚点前。
  3. 自检：用 verify_imports.py 跑一个真例 + 一个幻例，确认装上就能工作。

加 --hook 时额外做第 4 件事（无感接入）：
  4. 把 Paladin PreToolUse Hook 挂到宿主配置，让 AI 写 .py / 改代码 / 跑内联 Python 时
     被自动核验，无需主动调用。两个宿主各走各的原生协议，**不混用**：
       --target workbuddy  写 ~/.workbuddy/settings.json 的 hooks.PreToolUse
                           （Claude Code 协议，工具名 Write|Edit|Bash，需面板审核）
       --target cursor     写 ~/.cursor/hooks.json（Cursor 原生 {"version":1,...}，
                           preToolUse 工具名 Write|StrReplace，Shell 走 beforeShellExecution，
                           由 paladin/integrations/cursor_hook.py 薄适配层归一化）
       --target all        两个宿主都挂
     修改前自动备份为 *.bak-paladin。

不碰 MCP / connector 授权——那是可选增强层（L2/L3），需要人到电脑前点确认，
不是 Paladin 工作的前提。见 docs/PALADIN_QUICKSTART.md。

用法：
  python bootstrap.py                          # 默认安装 + 自检
  python bootstrap.py --dry-run                # 只演示要改什么，不写盘
  python bootstrap.py --soul /path/SOUL.md     # 指定 SOUL.md（测试/自定义）
  python bootstrap.py --skills-dir /path/skills  # 指定 skills 根目录
  python bootstrap.py --no-selfcheck           # 跳过自检（CI/离线场景）
  python bootstrap.py --hook                   # 挂 PreToolUse Hook（默认 workbuddy）
  python bootstrap.py --hook --target cursor   # 挂到 Cursor（原生 ~/.cursor/hooks.json）
  python bootstrap.py --hook --target all      # WorkBuddy + Cursor 都挂

退出码：0 全部成功；1 有失败；2 用法错误。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

SKILL_NAME = "paladin-anti-hallucination"
SKILL_VERSION = "2.0.0"

# 证据反射段：与 SOUL.md 现有版本逐字一致。用锚点幂等写入。
REFLECTION_HEADER = "## 证据反射（Paladin 内化）"
DEFAULT_ANCHOR = "## Boundaries"
REFLECTION_BLOCK = """## 证据反射（Paladin 内化）

任何存在性或事实断言——路径、类、函数、签名、CLI 子命令、数字、来源——先出示证据再说。不是「想起来查」，是本能：写代码先 grep 真实签名，报数字先给来源和时间。

三态：有证据才 verified；缺证据一律 unverified（留白，不等于假）；只有明确反证才 blocked。不因搜不到就判假，不把记忆或草案当已验证事实。

节拍：落盘即验、验后即记。blocked 必修正重验，形成闭环。核验通过 ≠ 行为正确——属性级、运行时语义、CLI 子命令这类静态盲区，靠 inspect 和实跑兜底。

这套纪律每次醒来自动在场，不靠触发词、不靠我记得调用工具。把失败变成不再重复的反射。

"""

SCRIPT_FILES = ("SKILL.md", "scripts/verify_imports.py", "scripts/tdoc_sources.py")

# 各宿主 Hook 挂载点：WorkBuddy 走 Claude Code 协议（hook_entry.py），Cursor 走原生
# hooks.json（cursor_hook.py 薄适配层归一化）。路径/matcher/生效说明各不同。
HOST_HOOK_CONFIGS = {
    "workbuddy": {
        "settings_default": Path.home() / ".workbuddy" / "settings.json",
        "matcher": "Write|Edit|Bash",
        "note": "需 WorkBuddy 面板审核后生效",
    },
    "cursor": {
        # Cursor 原生 hooks.json（{"version":1,...}），不是 Claude Code 那套。事件名
        # camelCase（preToolUse），文件编辑工具名 StrReplace（随版本漂移，matcher 宽匹配），
        # shell 命令走 beforeShellExecution 事件。适配入口是 cursor_hook.py。
        "settings_default": Path.home() / ".cursor" / "hooks.json",
        "matcher": "Write|StrReplace|Edit",
        "note": "Cursor 重载 hooks.json 生效（Settings→Hooks）",
    },
}


def default_soul_path() -> Path:
    """找当前用户的 SOUL.md。WorkBuddy 用户级身份目录。"""
    base = Path.home() / ".workbuddy"
    candidates = sorted(base.glob("user-*/SOUL.md"))
    if candidates:
        return candidates[0]
    return base / "SOUL.md"  # 兜底路径，调用方可用 --soul 覆盖


def script_source_dir() -> Path:
    """bootstrap.py 所在目录 = skill 源目录。"""
    return Path(__file__).resolve().parent


def install_scripts(skills_dir: Path, dry_run: bool) -> tuple[bool, str]:
    """把 skill 文件安装到 skills_dir/<skill_name>/，已存在且相同则跳过。"""
    src = script_source_dir()
    dst = skills_dir / SKILL_NAME
    lines = []
    ok = True
    for rel in SCRIPT_FILES:
        s, d = src / rel, dst / rel
        if not s.exists():
            ok = False
            lines.append(f"  MISS source: {s}")
            continue
        if d.exists() and d.read_bytes() == s.read_bytes():
            lines.append(f"  skip (identical): {rel}")
            continue
        if dry_run:
            lines.append(f"  would write: {rel}")
            continue
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, d)
        lines.append(f"  wrote: {rel}")
    return ok, "\n".join(lines)


def inject_reflection(soul: Path, dry_run: bool) -> tuple[bool, str]:
    """把证据反射段写入 SOUL.md，幂等。"""
    existing = soul.read_text(encoding="utf-8") if soul.exists() else ""
    if REFLECTION_HEADER in existing:
        return True, f"  skip: 已有证据反射段 -> {soul}"

    if not soul.exists():
        if dry_run:
            return True, f"  would create SOUL.md with reflection: {soul}"
        soul.parent.mkdir(parents=True, exist_ok=True)
        soul.write_text(REFLECTION_BLOCK, encoding="utf-8")
        return True, f"  created: {soul} (含证据反射段)"

    text = existing
    if DEFAULT_ANCHOR in text:
        new = text.replace(DEFAULT_ANCHOR, REFLECTION_BLOCK + DEFAULT_ANCHOR, 1)
        action = f"inserted before '{DEFAULT_ANCHOR}'"
    else:
        new = text.rstrip() + "\n\n" + REFLECTION_BLOCK
        action = "appended at end (anchor not found)"
    if dry_run:
        return True, f"  would {action} in {soul}"
    soul.write_text(new, encoding="utf-8")
    return True, f"  {action}: {soul}"


def selfcheck(skills_dir: Path) -> tuple[bool, str]:
    """装完自检：真例放行、幻例拦下。证明装上就能工作。"""
    verify = skills_dir / SKILL_NAME / "scripts" / "verify_imports.py"
    if not verify.exists():
        return False, f"  selfcheck skipped: {verify} not found"
    py = sys.executable
    root = str(script_source_dir().parent.parent)  # 仓库根（paladin-agent-repo）
    cases = [
        ("真例", "from paladin.verification.claim import verify_claim\n", 0),
        ("幻例", "from paladin.no_such_module_zzz import TotallyFake\n", 1),
    ]
    lines, ok = [], True
    for label, code, expected in cases:
        p = subprocess.run(
            [py, str(verify), "-", "--root", root],
            input=code, text=True, capture_output=True, encoding="utf-8",
        )
        passed = p.returncode == expected
        ok = ok and passed
        lines.append(f"  {label}: exit={p.returncode} (expect {expected}) -> {'OK' if passed else 'FAIL'}")
    return ok, "\n".join(lines)


def install_hook(
    settings_path: Path,
    *,
    store_dir: str,
    dry_run: bool,
    matcher: str = "Write|Edit|Bash",
    note: str = "需宿主面板审核后生效",
) -> tuple[bool, str]:
    """把 Paladin PreToolUse Hook 挂到 WorkBuddy settings.json（Claude Code 兼容格式，幂等）。

    只追加 hooks.PreToolUse 一个 matcher，不动已有 hooks；command 用当前解释器 +
    仓库内 hook_entry.py（自注入 sys.path，零 pip install、零第三方依赖）。
    Cursor 不用这个函数——它走原生 ~/.cursor/hooks.json，见 install_cursor_hook。
    """
    hook_entry = script_source_dir().parent.parent / "paladin" / "integrations" / "hook_entry.py"
    if not hook_entry.exists():
        return False, f"  MISS hook entry: {hook_entry}"

    settings_path = Path(settings_path).expanduser()
    data: dict = {}
    if settings_path.exists():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            return False, f"  cannot read settings.json: {exc}"

    command = f"{sys.executable} {hook_entry} --store {store_dir}"

    # 幂等：已挂 Paladin hook 则跳过
    for m in data.get("hooks", {}).get("PreToolUse", []):
        for hk in m.get("hooks", []):
            if "hook_entry" in hk.get("command", "") or "paladin" in hk.get("command", ""):
                return True, f"  skip: 已挂 Paladin PreToolUse hook"

    entry = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
    data.setdefault("hooks", {}).setdefault("PreToolUse", []).append(entry)

    if dry_run:
        return True, f"  would add PreToolUse hook -> {settings_path}"

    if settings_path.exists():
        shutil.copy2(settings_path, settings_path.with_suffix(settings_path.suffix + ".bak-paladin"))
    try:
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        return False, f"  write settings.json failed: {exc}"
    return True, f"  added PreToolUse hook -> {settings_path}（{note}）"


def install_cursor_hook(
    hooks_path: Path,
    *,
    store_dir: str,
    dry_run: bool,
    matcher: str = "Write|StrReplace|Edit",
) -> tuple[bool, str]:
    """把 Paladin Hook 挂到 Cursor 原生 ~/.cursor/hooks.json（不复用 WorkBuddy 的 JSON）。

    Cursor 是另一套结构：{"version":1,"hooks":{"preToolUse":[...],"beforeShellExecution":[...]}}，
    事件名 camelCase、文件编辑工具名 StrReplace、shell 命令走 beforeShellExecution。
    适配入口是仓库内 cursor_hook.py（把 Cursor payload 归一化成 paladin_hook 认识的格式）。
    不设 failClosed：误报刚修、未在真实 Cursor 验证过，失败应放行。
    """
    cursor_entry = script_source_dir().parent.parent / "paladin" / "integrations" / "cursor_hook.py"
    if not cursor_entry.exists():
        return False, f"  MISS cursor hook entry: {cursor_entry}"

    hooks_path = Path(hooks_path).expanduser()
    data: dict = {}
    if hooks_path.exists():
        try:
            data = json.loads(hooks_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            return False, f"  cannot read hooks.json: {exc}"
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", 1)
    hooks = data.setdefault("hooks", {})

    pre_cmd = f"{sys.executable} {cursor_entry} --event preToolUse --store {store_dir}"
    shell_cmd = f"{sys.executable} {cursor_entry} --event beforeShellExecution --store {store_dir}"

    def _is_paladin(entry) -> bool:
        return isinstance(entry, dict) and "cursor_hook" in str(entry.get("command", ""))

    def _points_at_current_entry(entry) -> bool:
        return isinstance(entry, dict) and str(cursor_entry) in str(entry.get("command", ""))

    # 幂等：preToolUse 与 beforeShellExecution 都已挂且指向当前仓库脚本才跳过
    if any(_points_at_current_entry(e) for e in hooks.get("preToolUse", [])) and any(
        _points_at_current_entry(e) for e in hooks.get("beforeShellExecution", [])
    ):
        return True, f"  skip: 已挂 Paladin Cursor hook"

    # 合并：移除旧/半成品的 paladin hook（command 指向别处或脚本缺失），追加当前仓库的两条
    pre = [e for e in hooks.get("preToolUse", []) if not _is_paladin(e)]
    pre.append({"command": pre_cmd, "matcher": matcher})
    shell = [e for e in hooks.get("beforeShellExecution", []) if not _is_paladin(e)]
    shell.append({"command": shell_cmd})
    hooks["preToolUse"] = pre
    hooks["beforeShellExecution"] = shell

    if dry_run:
        return True, f"  would add preToolUse + beforeShellExecution hooks -> {hooks_path}"

    if hooks_path.exists():
        shutil.copy2(hooks_path, hooks_path.with_suffix(hooks_path.suffix + ".bak-paladin"))
    try:
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        return False, f"  write hooks.json failed: {exc}"
    return True, f"  added preToolUse + beforeShellExecution hooks -> {hooks_path}（Cursor 重载 hooks.json 生效）"


def main() -> int:
    ap = argparse.ArgumentParser(description="Paladin 防幻觉 Skill 一键接入（L1 内化层）")
    ap.add_argument("--soul", type=Path, default=None, help="目标 SOUL.md 路径")
    ap.add_argument("--skills-dir", type=Path, default=None, help="skills 根目录")
    ap.add_argument("--dry-run", action="store_true", help="只演示，不写盘")
    ap.add_argument("--no-selfcheck", action="store_true", help="跳过自检")
    ap.add_argument("--hook", action="store_true", help="额外挂 PreToolUse Hook（无感接入）")
    ap.add_argument(
        "--target", choices=["workbuddy", "cursor", "all"], default="workbuddy",
        help="Hook 挂载宿主：workbuddy（默认）/ cursor / all",
    )
    ap.add_argument("--settings", type=Path, default=None, help="WorkBuddy settings.json 路径（覆盖默认）")
    ap.add_argument("--cursor-settings", type=Path, default=None, help="Cursor hooks.json 路径（覆盖默认 ~/.cursor/hooks.json）")
    args = ap.parse_args()

    soul = (args.soul or default_soul_path()).expanduser().resolve()
    skills_dir = (args.skills_dir or (Path.home() / ".workbuddy" / "skills")).expanduser().resolve()

    print(f"[paladin bootstrap v{SKILL_VERSION}]")
    print(f"  SOUL.md   : {soul}")
    print(f"  skills dir: {skills_dir}")
    if args.dry_run:
        print("  mode      : DRY RUN (不写盘)")

    print("\n[1/3] 安装 Skill 脚本")
    ok1, msg = install_scripts(skills_dir, args.dry_run)
    print(msg)

    print("\n[2/3] 写入证据反射段")
    ok2, msg = inject_reflection(soul, args.dry_run)
    print(msg)

    ok3 = True
    if not args.dry_run and not args.no_selfcheck:
        print("\n[3/3] 自检（真例放行 / 幻例拦下）")
        ok3, msg = selfcheck(skills_dir)
        print(msg)
    else:
        print("\n[3/3] 自检跳过（dry-run 或 --no-selfcheck）")

    ok4 = True
    if args.hook:
        store_dir = str(Path.home() / ".paladin" / "capsules")
        chosen = {
            "workbuddy": args.target in ("workbuddy", "all"),
            "cursor": args.target in ("cursor", "all"),
        }
        print("\n[4/4] 挂 PreToolUse Hook（无感接入）")
        for host in ("workbuddy", "cursor"):
            if not chosen[host]:
                continue
            cfg = HOST_HOOK_CONFIGS[host]
            override = args.settings if host == "workbuddy" else args.cursor_settings
            target = (override or cfg["settings_default"]).expanduser().resolve()
            if host == "workbuddy":
                sub_ok, msg = install_hook(
                    target,
                    store_dir=store_dir,
                    dry_run=args.dry_run,
                    matcher=cfg["matcher"],
                    note=cfg["note"],
                )
            else:
                sub_ok, msg = install_cursor_hook(
                    target,
                    store_dir=store_dir,
                    dry_run=args.dry_run,
                    matcher=cfg["matcher"],
                )
            ok4 = ok4 and sub_ok
            print(f"  [{host}] {msg}")
        if ok4 and not args.dry_run:
            print("   提示：Hook 生效需宿主审核/重载；修改前已备份配置为 *.bak-paladin")

    ok = ok1 and ok2 and ok3 and ok4
    print("\n" + ("✅ 接入完成：L1 内化层已就位，零人确认即可工作。" if ok else "❌ 接入未完成，见上面 FAIL/MISS 项。"))
    if ok:
        print("   可选增强（需人确认，非前提）：L2 MCP 挂 paladin-gate；L3 腾讯文档取事实来源。")
        print("   已挂 Hook（--hook）时，AI 写 .py/改代码/跑内联 Python 会被自动核验，无需主动调用。")
        print("   详见 docs/PALADIN_QUICKSTART.md")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
