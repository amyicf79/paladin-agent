"""防幻觉 Skill 脚本回归：仓库内副本与 verify_code 同源，锁定真实样本与已知边界。

Skill 脚本是 verify_code 规则的手工副本，本文件用同一批样本做判定级 + 消息级对比，
规则改动导致两边漂移时会失败。不依赖用户级 ~/.workbuddy 副本，CI 可自包含运行。
"""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

from paladin.experience.mcp_tools import PaladinTools
from paladin.experience.store import CapsuleStore

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_SCRIPT = REPO_ROOT / "skills" / "paladin-anti-hallucination" / "scripts" / "verify_imports.py"

# 本轮真实踩过的幻觉，期望两边都拦
REAL_HALLUCINATIONS = [
    (
        "from paladin.entropy_budget import EntropyBudget\n",
        "module 'paladin.entropy_budget' not found",
    ),
    (
        "from paladin.gating.metacognition_gate import decide\n",
        "has no symbol 'decide'",
    ),
    (
        "from paladin.gating.entropy_budget import compute_budget\n",
        "has no symbol 'compute_budget'",
    ),
]

# 正确 API，期望两边都放行（防误杀）
REAL_API = (
    "from paladin.gating.entropy_budget import EntropyBudget\n"
    "from paladin.gating.metacognition_gate import MetacognitionGate\n"
    "from paladin.experience_store import Experience\n"
    "from paladin.cli import main\n"
    "print(EntropyBudget, MetacognitionGate, Experience, main)\n"
)

# 静态核验已知盲区：锁定行为，避免误以为这些也能被拦
BOUNDARY_CASES = [
    "from paladin.experience_store import Experience\nexp = Experience()\nexp.action = 'buy'\n",
    "from paladin.cli import main\nmain(['validate'])\n",
    "from paladin.experience.capsule import *\nprint(CapsuleStatus)\n",
]


@pytest.fixture(scope="module")
def skill_script():
    spec = importlib.util.spec_from_file_location("paladin_verify_imports_under_test", SKILL_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tools(tmp_path):
    return PaladinTools(CapsuleStore(tmp_path / "caps"), cwd=str(REPO_ROOT))


def _skill_messages(violations: List[dict]) -> List[str]:
    return [str(v["message"]) for v in violations]


def _verify(tools, code: str) -> dict:
    return tools.verify_code({
        "code": code,
        "policy": {"check_references": True, "reference_roots": [str(REPO_ROOT)]},
    })


@pytest.mark.parametrize("code,fragment", REAL_HALLUCINATIONS)
def test_real_hallucinations_blocked_by_both(skill_script, tools, code, fragment):
    sv = skill_script.check_source(code, root=REPO_ROOT)
    rv = _verify(tools, code)
    assert sv, f"skill script missed: {code}"
    assert rv["passed"] is False, rv["violations"]
    assert any(fragment in m for m in _skill_messages(sv)), sv
    assert any(fragment in v for v in rv["violations"]), rv["violations"]
    # 同源要求：undefined_reference 的文本也必须一致，不只是判定一致
    assert _skill_messages(sv) == rv["violations"], (sv, rv["violations"])


def test_syntax_error_blocked_by_both(skill_script, tools):
    code = "def f(:\n    pass\n"
    sv = skill_script.check_source(code, root=REPO_ROOT)
    rv = _verify(tools, code)
    assert sv and "SyntaxError" in _skill_messages(sv)[0]
    assert rv["passed"] is False
    assert any(v.startswith("SyntaxError:") for v in rv["violations"])


def test_real_api_passes_both(skill_script, tools):
    assert skill_script.check_source(REAL_API, root=REPO_ROOT) == []
    rv = _verify(tools, REAL_API)
    assert rv["passed"] is True and rv["violations"] == [], rv["violations"]


@pytest.mark.parametrize("code", BOUNDARY_CASES)
def test_known_static_boundaries_are_documented_by_tests(skill_script, tools, code):
    """属性级 / CLI 子命令 / 星号导入不在静态核验能力内：通过 ≠ 行为正确。"""
    assert skill_script.check_source(code, root=REPO_ROOT) == []
    rv = _verify(tools, code)
    assert rv["passed"] is True and rv["violations"] == [], rv["violations"]


def test_nearest_neighbour_suggestions_stay_clean(skill_script, tools):
    """双实现都必须给出真目标，且不输出公共前缀噪声 / 无关建议。"""
    bad_mod = "from paladin.entropy_budget import EntropyBudget\n"
    assert any(
        "paladin.gating.entropy_budget" in m
        for m in _skill_messages(skill_script.check_source(bad_mod, root=REPO_ROOT))
    )
    assert any("paladin.gating.entropy_budget" in v for v in _verify(tools, bad_mod)["violations"])

    bad_sym = "from paladin.gating.entropy_budget import compute_budget\n"
    assert any(
        "compute_entropy" in m
        for m in _skill_messages(skill_script.check_source(bad_sym, root=REPO_ROOT))
    )
    assert any("compute_entropy" in v for v in _verify(tools, bad_sym)["violations"])

    for code in ("import configs\n", "from myproj.core import X\n"):
        sv = skill_script.check_source(code, root=REPO_ROOT)
        rv = _verify(tools, code)
        assert sv and rv["passed"] is False, (code, sv, rv["violations"])
        assert all("did you mean" not in m for m in _skill_messages(sv)), sv
        assert all("did you mean" not in v for v in rv["violations"]), rv["violations"]


# 退出码集中成一张表，参数表从这里取值；避免裸字面量 1 在用例 ID 中被误读为 -1
CLI_EXIT = {"pass": 0, "violation": 1, "usage_error": 2}


@pytest.mark.parametrize(
    "source,root,expected",
    [
        pytest.param(REAL_API, REPO_ROOT, CLI_EXIT["pass"], id="valid-code"),
        pytest.param(
            "from paladin.entropy_budget import EntropyBudget\n",
            REPO_ROOT,
            CLI_EXIT["violation"],
            id="hallucination",
        ),
        pytest.param(
            "",
            REPO_ROOT.parent / "no-such-root",
            CLI_EXIT["usage_error"],
            id="bad-root",
        ),
    ],
)
def test_skill_cli_exit_codes(skill_script, monkeypatch, source, root, expected):
    """规程承诺的 0 / 1 / 2 退出码必须成立。"""
    monkeypatch.setattr(sys, "stdin", io.StringIO(source))
    assert skill_script.main(["-", "--root", str(root)]) == expected


# --------------------------------------------------------------------------- #
# bootstrap.py 一键接入：幂等 / 不破坏已有内容 / 装完自检真放行幻拦下
# 这是"别人零人确认快速接入"的核心承诺，必须锁死。
# --------------------------------------------------------------------------- #
BOOTSTRAP = REPO_ROOT / "skills" / "paladin-anti-hallucination" / "bootstrap.py"


def _run_bootstrap(soul: Path, skills: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(BOOTSTRAP), "--soul", str(soul),
         "--skills-dir", str(skills), *extra],
        text=True, capture_output=True, encoding="utf-8",
    )


def test_bootstrap_installs_and_selfchecks(tmp_path):
    """首次接入：脚本落地、SOUL.md 有反射段、自检真例放行幻例拦下。"""
    soul = tmp_path / "SOUL.md"
    skills = tmp_path / "skills"
    soul.write_text("# 我的灵魂\n\n## Boundaries\n\n边界。\n", encoding="utf-8")
    p = _run_bootstrap(soul, skills)
    assert p.returncode == 0, p.stdout + p.stderr
    assert (skills / "paladin-anti-hallucination" / "scripts" / "verify_imports.py").exists()
    assert "证据反射（Paladin 内化）" in soul.read_text(encoding="utf-8")
    assert "真例: exit=0" in p.stdout
    assert "幻例: exit=1" in p.stdout


def test_bootstrap_idempotent_and_preserves_existing(tmp_path):
    """重跑幂等：SOUL.md 字节数不变、原有内容保留；只写一次反射段。"""
    soul = tmp_path / "SOUL.md"
    skills = tmp_path / "skills"
    soul.write_text("# 我的灵魂\n\n原有内容不能丢。\n\n## Boundaries\n\n边界。\n", encoding="utf-8")
    assert _run_bootstrap(soul, skills).returncode == 0
    after_first = soul.read_bytes()
    assert _run_bootstrap(soul, skills).returncode == 0
    assert soul.read_bytes() == after_first  # 重跑不写一个字节
    text = soul.read_text(encoding="utf-8")
    assert "原有内容不能丢。" in text
    assert text.count("## 证据反射（Paladin 内化）") == 1  # 只有一段


def test_bootstrap_dry_run_does_not_write(tmp_path):
    """--dry-run 只演示不写盘。"""
    soul = tmp_path / "SOUL.md"
    skills = tmp_path / "skills"
    p = _run_bootstrap(soul, skills, "--dry-run")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "DRY RUN" in p.stdout
    assert not soul.exists()
    assert not skills.exists()


def test_bootstrap_hook_target_cursor_writes_native_hooks_json(tmp_path):
    """--hook --target cursor 写 ~/.cursor/hooks.json（Cursor 原生格式，非 Claude Code）。

    Cursor 是 {"version":1,"hooks":{"preToolUse":[...],"beforeShellExecution":[...]}}，
    事件名 camelCase、文件编辑工具名 StrReplace、shell 命令走 beforeShellExecution；
    适配入口 cursor_hook.py，不设 failClosed（fail-open）。
    """
    soul = tmp_path / "SOUL.md"
    skills = tmp_path / "skills"
    hf = tmp_path / "cursor" / "hooks.json"
    p = _run_bootstrap(
        soul, skills,
        "--hook", "--target", "cursor", "--cursor-settings", str(hf), "--no-selfcheck",
    )
    assert p.returncode == 0, p.stdout + p.stderr
    data = json.loads(hf.read_text(encoding="utf-8"))
    assert data["version"] == 1
    hooks = data["hooks"]
    assert set(hooks) >= {"preToolUse", "beforeShellExecution"}
    # preToolUse：matcher 覆盖文件写入工具（含 StrReplace）
    pre = hooks["preToolUse"]
    assert len(pre) == 1
    assert "StrReplace" in pre[0]["matcher"] and "Write" in pre[0]["matcher"]
    assert "cursor_hook.py" in pre[0]["command"]
    assert "--event preToolUse" in pre[0]["command"]
    assert "failClosed" not in pre[0]  # 不设 failClosed，fail-open
    # beforeShellExecution：shell 命令
    shell = hooks["beforeShellExecution"]
    assert len(shell) == 1
    assert "cursor_hook.py" in shell[0]["command"]
    assert "--event beforeShellExecution" in shell[0]["command"]
    assert "failClosed" not in shell[0]

    # 幂等：再跑一次应识别已挂、不重复追加
    p2 = _run_bootstrap(
        soul, skills,
        "--hook", "--target", "cursor", "--cursor-settings", str(hf), "--no-selfcheck",
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr
    data2 = json.loads(hf.read_text(encoding="utf-8"))
    assert len(data2["hooks"]["preToolUse"]) == 1
    assert len(data2["hooks"]["beforeShellExecution"]) == 1


def test_bootstrap_hook_target_all_covers_both_hosts(tmp_path):
    """--hook --target all 同时挂 workbuddy 与 cursor，两套格式各自正确、互不混用。"""
    soul = tmp_path / "SOUL.md"
    skills = tmp_path / "skills"
    wb = tmp_path / "wb" / "settings.json"
    hf = tmp_path / "cursor" / "hooks.json"
    p = _run_bootstrap(
        soul, skills,
        "--hook", "--target", "all",
        "--settings", str(wb), "--cursor-settings", str(hf), "--no-selfcheck",
    )
    assert p.returncode == 0, p.stdout + p.stderr
    wb_data = json.loads(wb.read_text(encoding="utf-8"))
    cs_data = json.loads(hf.read_text(encoding="utf-8"))
    # workbuddy：Claude Code 格式 hooks.PreToolUse（PascalCase），matcher Write|Edit|Bash
    assert len(wb_data["hooks"]["PreToolUse"]) == 1
    assert wb_data["hooks"]["PreToolUse"][0]["matcher"] == "Write|Edit|Bash"
    assert "hook_entry.py" in wb_data["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    # cursor：原生 hooks.json（version:1 + camelCase 事件），matcher 含 StrReplace
    assert cs_data["version"] == 1
    assert set(cs_data["hooks"]) >= {"preToolUse", "beforeShellExecution"}
    assert "StrReplace" in cs_data["hooks"]["preToolUse"][0]["matcher"]
    assert "cursor_hook.py" in cs_data["hooks"]["preToolUse"][0]["command"]
