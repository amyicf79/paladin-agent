"""核验轨迹：落盘、三态、fix_state 闭环、旁路降级、CLI 回看、双入口留痕。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from paladin.verification import trace_log
from paladin.experience.mcp_tools import PaladinTools
from paladin.experience.store import CapsuleStore

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_SCRIPT = REPO_ROOT / "skills" / "paladin-anti-hallucination" / "scripts" / "verify_imports.py"


@pytest.fixture
def trace_file(tmp_path: Path) -> Path:
    return tmp_path / "verify-trace.jsonl"


# --------------------------------------------------------------------------- #
# 落盘与读取
# --------------------------------------------------------------------------- #
def test_record_and_read_last(trace_file: Path):
    trace_log.record("verify_code", "a.py", "verified", 0, path=trace_file)
    trace_log.record("verify_code", "b.py", "blocked", 2, path=trace_file)
    trace_log.record("verify_imports", "c.py", "unverified", 0, path=trace_file)

    rows = trace_log.read_last(10, path=trace_file)
    assert [r["subject"] for r in rows] == ["a.py", "b.py", "c.py"]
    assert [r["verdict"] for r in rows] == ["verified", "blocked", "unverified"]
    assert rows[1]["violations"] == 2
    assert all("ts" in r and "fix_state" in r for r in rows)


def test_read_last_limits_and_skips_bad_lines(trace_file: Path):
    for i in range(5):
        trace_log.record("v", f"f{i}", "verified", 0, path=trace_file)
    with trace_file.open("a", encoding="utf-8") as fh:
        fh.write("NOT JSON\n")
    assert len(trace_log.read_last(2, path=trace_file)) == 2
    assert len(trace_log.read_last(0, path=trace_file)) == 0
    assert all(r["subject"].startswith("f") for r in trace_log.read_last(99, path=trace_file))


def test_fix_state_closure(trace_file: Path):
    trace_log.record("verify_code", "x.py", "blocked", 1, path=trace_file)
    trace_log.record("verify_code", "x.py", "verified", 0, path=trace_file)
    trace_log.record("verify_code", "other.py", "verified", 0, path=trace_file)
    rows = trace_log.read_last(10, path=trace_file)
    assert rows[0]["fix_state"] == "first_pass"
    assert rows[1]["fix_state"] == "after_fix"
    assert rows[2]["fix_state"] == "first_pass"


def test_env_override(trace_file: Path, monkeypatch):
    monkeypatch.setenv(trace_log.ENV_TRACE, str(trace_file))
    trace_log.record("verify_code", "env.py", "verified", 0)
    assert trace_log.trace_path() == trace_file
    assert trace_log.read_last(1)[0]["subject"] == "env.py"


def test_stats(trace_file: Path):
    trace_log.record("v", "a", "verified", 0, path=trace_file)
    trace_log.record("v", "b", "blocked", 1, path=trace_file)
    trace_log.record("v", "b", "verified", 0, path=trace_file)
    s = trace_log.read_stats(path=trace_file)
    assert s == {"total": 3, "verified": 2, "unverified": 0, "blocked": 1, "after_fix": 1}


def test_bad_verdict_downgrades_to_unverified(trace_file: Path):
    trace_log.record("v", "a", "nonsense", 0, path=trace_file)
    assert trace_log.read_last(1, path=trace_file)[0]["verdict"] == "unverified"


def test_write_failure_never_raises(tmp_path: Path):
    # 目录路径当文件用 → open 失败，record 必须静默返回 None
    blocker = tmp_path / "a-dir"
    blocker.mkdir()
    assert trace_log.record("v", "a", "verified", 0, path=blocker) is None
    assert trace_log.read_last(5, path=blocker) == []


# --------------------------------------------------------------------------- #
# verify_code 入口留痕
# --------------------------------------------------------------------------- #
def _tools(tmp_path: Path) -> PaladinTools:
    return PaladinTools(CapsuleStore(tmp_path / "store"), cwd=str(REPO_ROOT))


def test_verify_code_traces_verified_and_blocked(tmp_path: Path, monkeypatch):
    tf = tmp_path / "vc.jsonl"
    monkeypatch.setenv(trace_log.ENV_TRACE, str(tf))
    t = _tools(tmp_path)
    t.verify_code({"code": "from paladin.gating.entropy_budget import EntropyBudget\n"})
    t.verify_code({"code": "from paladin.entropy_budget import EntropyBudget\n"})
    rows = trace_log.read_last(5)
    assert [r["verdict"] for r in rows] == ["verified", "blocked"]


def test_verify_code_trace_error_paths(tmp_path: Path, monkeypatch):
    tf = tmp_path / "vc.jsonl"
    monkeypatch.setenv(trace_log.ENV_TRACE, str(tf))
    t = _tools(tmp_path)
    t.verify_code({})  # 缺参数
    rows = trace_log.read_last(5)
    assert rows[0]["verdict"] == "unverified"
    assert rows[0]["subject"] == "<no-input>"


# --------------------------------------------------------------------------- #
# Skill 脚本入口留痕 + 副本一致
# --------------------------------------------------------------------------- #
def _load_skill_module():
    spec = importlib.util.spec_from_file_location("verify_imports_under_test", SKILL_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_skill_script_traces_pass_and_block(tmp_path: Path, monkeypatch):
    tf = tmp_path / "skill.jsonl"
    monkeypatch.setenv("PALADIN_VERIFY_TRACE", str(tf))
    mod = _load_skill_module()
    rc = mod.main([str(SKILL_SCRIPT), "--root", str(REPO_ROOT)])
    assert rc == 0
    rows = [json.loads(x) for x in tf.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["verifier"] == "verify_imports" and rows[-1]["verdict"] == "verified"

    bad = tmp_path / "hallucination.py"
    bad.write_text("from paladin.entropy_budget import EntropyBudget\n", encoding="utf-8")
    rc = mod.main([str(bad), "--root", str(REPO_ROOT)])
    assert rc == 1
    rows = [json.loads(x) for x in tf.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["verdict"] == "blocked" and rows[-1]["violations"] >= 1


def test_skill_script_and_repo_have_identical_schema(monkeypatch, tmp_path: Path):
    """仓库内脚本与用户级副本必须逐字一致（之前的手工同源风险点）。"""
    user_copy = Path.home() / ".workbuddy" / "skills" / "paladin-anti-hallucination" / "scripts" / "verify_imports.py"
    if not user_copy.is_file():
        pytest.skip("user-level skill copy not installed")
    assert SKILL_SCRIPT.read_bytes() == user_copy.read_bytes()


# --------------------------------------------------------------------------- #
# CLI verify-log
# --------------------------------------------------------------------------- #
def test_cli_verify_log_table_and_json(trace_file: Path, capsys):
    from paladin.cli import main

    trace_log.record("verify_code", "a.py", "blocked", 1, path=trace_file)
    trace_log.record("verify_code", "a.py", "verified", 0, path=trace_file)
    rc = main(["verify-log", "--last", "5", "--path", str(trace_file)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "after_fix=1" in out and "a.py" in out

    rc = main(["verify-log", "--json", "--path", str(trace_file)])
    out = capsys.readouterr().out
    assert rc == 0
    data = json.loads(out)
    assert len(data) == 2


def test_cli_verify_log_empty(trace_file: Path, capsys):
    from paladin.cli import main

    rc = main(["verify-log", "--path", str(trace_file)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "no records yet" in out
