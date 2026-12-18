"""5 个 MCP Tools 的契约测试（闭环 + 边界 + 防毒）。"""
import sys

import pytest

from paladin.experience.capsule import CapsuleStatus, EnvSignature
from paladin.experience.mcp_tools import INSTRUCTIONS, TOOLS, PaladinTools, list_tools
from paladin.experience.store import CapsuleStore

ENV = {"os_name": "linux", "python_version": "3.12", "runtime_mode": "stdlib"}
LINUX = EnvSignature(**ENV)


@pytest.fixture
def tools(tmp_path):
    return PaladinTools(CapsuleStore(tmp_path / "capsules"), cwd=str(tmp_path))


def record_one(tools, **over):
    args = {
        "trigger_pattern": "import broke after package move",
        "error_signature": "err_abc123",
        "solution_summary": "rewrite relative imports to absolute",
        "solution_steps": ["find file", "resolve target", "rewrite"],
        "patch_or_snippet": "- from ..codegen import x\n+ from paladin.core.codegen import x",
        "env": ENV,
        "source_agent": "paladin",
    }
    args.update(over)
    return tools.record_experience(args)


# --------------------------------------------------------------------------- #
# schema 契约
# --------------------------------------------------------------------------- #
def test_five_tools_exposed_with_valid_schema():
    names = [t["name"] for t in list_tools()]
    assert names == [
        "recall_experience", "check_budget", "verify_code", "record_experience", "report_outcome",
    ]
    assert len(TOOLS) == 5
    for t in TOOLS:
        assert t["description"]
        assert t["inputSchema"]["type"] == "object"
        assert isinstance(t["inputSchema"]["properties"], dict)

    by_name = {t["name"]: t for t in TOOLS}
    assert set(by_name["recall_experience"]["inputSchema"]["required"]) == {"query", "env"}
    # 关键修正：report_outcome 必须要求 agent，否则永远无法晋升
    assert set(by_name["report_outcome"]["inputSchema"]["required"]) == {"capsule_id", "outcome", "agent"}
    assert set(by_name["check_budget"]["inputSchema"]["required"]) == {"task_id", "action_type", "attempt_count"}
    assert set(by_name["record_experience"]["inputSchema"]["required"]) == {
        "trigger_pattern", "solution_summary", "solution_steps", "env", "source_agent",
    }


def test_instructions_cover_closed_loop():
    for tool in ("recall_experience", "check_budget", "verify_code", "record_experience", "report_outcome"):
        assert tool in INSTRUCTIONS


# --------------------------------------------------------------------------- #
# 闭环：verify -> record(quarantine) -> 另一 Agent report(success) -> active -> recall
# --------------------------------------------------------------------------- #
def test_full_closed_loop(tools):
    # 1) verify_code：安全代码 + 真实命令
    v = tools.verify_code({
        "code": "def add(a, b):\n    return a + b\n",
        "check_command": f'{sys.executable} -c "print(1)"',
        "policy": {"allow_subprocess": True, "timeout_sec": 10},
    })
    assert v["passed"] is True and v["sandbox_policy_passed"] is True
    assert v["violations"] == []
    ev = v["evidence"]
    assert ev["validator_version"] == "paladin-sandbox/2.0"
    assert ev["exec_ms"] >= 0

    # 2) record_experience -> 隔离区
    r = record_one(tools, evidence=ev)
    cid = r["capsule_id"]
    assert r["status"] == "quarantine"
    assert r["initial_reputation"] == 0.5

    # 3) 召回不到（隔离区不参与常规召回）
    q = tools.recall_experience({"query": "import broke after package move", "env": ENV})
    assert q["matched"] is False and q["recommendation"] == "no_match"

    # 4) 另一 Agent 复现成功 -> 晋升 active
    rep = tools.report_outcome({"capsule_id": cid, "outcome": "success", "agent": "cursor"})
    assert rep["previous_status"] == "quarantine"
    assert rep["new_status"] == "active"
    assert rep["action_taken"] == "promoted"

    # 5) 召回命中
    q = tools.recall_experience({"query": "import broke after package move", "env": ENV})
    assert q["matched"] is True and q["exact_env_match"] is True
    assert q["recommendation"] == "use_capsule"
    cap = q["capsules"][0]
    assert cap["capsule_id"] == cid and cap["status"] == "active"
    assert cap["env_warning"] is None
    assert cap["patch_or_snippet"].startswith("- from ..codegen")


def test_record_strips_self_claimed_reproduction(tools):
    ev = {
        "passed": True, "validator_version": "paladin-sandbox/2.0",
        "command_or_check": "pytest -q", "stdout_summary": "8 passed",
        "sandbox_policy_passed": True, "reproduction_count": 5, "reproduced_by": ["cursor"],
    }
    r = record_one(tools, evidence=ev)
    c = tools.store.get(r["capsule_id"])
    assert c.status == CapsuleStatus.QUARANTINE
    assert c.evidence.reproduction_count == 0
    assert c.evidence.reproduced_by == []


def test_same_agent_success_does_not_promote(tools):
    ev = {"passed": True, "validator_version": "v", "command_or_check": "pytest", "sandbox_policy_passed": True}
    r = record_one(tools, evidence=ev)
    rep = tools.report_outcome({"capsule_id": r["capsule_id"], "outcome": "success", "agent": "paladin"})
    assert rep["new_status"] == "quarantine"


def test_failure_path_demote_then_poison_then_blocked(tools):
    ev = {"passed": True, "validator_version": "v", "command_or_check": "pytest", "sandbox_policy_passed": True}
    cid = record_one(tools, evidence=ev)["capsule_id"]
    tools.report_outcome({"capsule_id": cid, "outcome": "success", "agent": "cursor"})

    rep1 = tools.report_outcome({"capsule_id": cid, "outcome": "failure", "agent": "cursor"})
    assert rep1["new_status"] == "quarantine"
    assert rep1["action_taken"] == "demoted_to_quarantine"

    rep2 = tools.report_outcome({"capsule_id": cid, "outcome": "failure", "agent": "cursor"})
    assert rep2["new_status"] == "poisoned"
    assert rep2["action_taken"] == "quarantined_and_blocked"

    q = tools.recall_experience({"query": "import broke after package move", "env": ENV})
    assert q["matched"] is False


def test_unsafe_outcome_blocks_everything(tools):
    ev = {"passed": True, "validator_version": "v", "command_or_check": "pytest", "sandbox_policy_passed": True}
    cid = record_one(tools, evidence=ev)["capsule_id"]
    tools.report_outcome({"capsule_id": cid, "outcome": "success", "agent": "cursor"})
    rep = tools.report_outcome({"capsule_id": cid, "outcome": "unsafe", "agent": "cursor"})
    assert rep["new_status"] == "poisoned"
    assert rep["new_reputation_score"] == 0.0


def test_duplicate_record_and_parent_versioning(tools):
    ev = {"passed": True, "validator_version": "v", "command_or_check": "pytest", "sandbox_policy_passed": True}
    r1 = record_one(tools, evidence=ev)
    r2 = record_one(tools, evidence=ev)
    assert r1["capsule_id"] == r2["capsule_id"]
    assert "已存在" in r2["message"]

    r3 = record_one(tools, parent_id=r1["capsule_id"], solution_summary="v2 rewrite with ast")
    parent = tools.store.get(r1["capsule_id"])
    child = tools.store.get(r3["capsule_id"])
    assert parent.status == CapsuleStatus.DEPRECATED
    assert parent.superseded_by == child.capsule_id
    assert child.version == 2 and child.parent_id == parent.capsule_id
    assert r3["status"] == "quarantine"


def test_parent_not_found(tools):
    r = record_one(tools, parent_id="cap_missing")
    assert "error" in r


# --------------------------------------------------------------------------- #
# verify_code 边界
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("code,needle", [
    ("import os\nos.system('rm -rf /')\n", "os.system"),
    ("import subprocess\nsubprocess.Popen(['rm', '-rf', '/'])\n", "dangerous command"),
    ("eval('1+1')\n", "eval"),
    ("open('/etc/passwd').read()\n", "outside allowed roots"),
    ("import socket\ns = socket.socket()\n", "network module"),
    ("def broken(:\n    pass\n", "SyntaxError"),
])
def test_verify_code_blocks_dangerous(code, needle, tools):
    v = tools.verify_code({"code": code})
    assert v["passed"] is False
    assert v["sandbox_policy_passed"] is False
    assert any(needle in x for x in v["violations"])


def test_verify_code_network_allowed_by_policy(tools):
    v = tools.verify_code({"code": "import socket\n", "policy": {"allow_network": True}})
    assert v["passed"] is True and v["violations"] == []


def test_verify_code_check_command_needs_allow_subprocess(tools):
    v = tools.verify_code({
        "code": "x = 1\n",
        "check_command": f'{sys.executable} -c "print(1)"',
    })
    assert v["passed"] is False
    assert any("allow_subprocess" in x for x in v["violations"])


def test_verify_code_file_path_input_and_failing_command(tmp_path, tools):
    f = tmp_path / "tool.py"
    f.write_text("x = 1\n", encoding="utf-8")
    v = tools.verify_code({
        "file_path": str(f),
        "check_command": f'{sys.executable} -c "import sys; sys.exit(2)"',
        "policy": {"allow_subprocess": True, "timeout_sec": 10},
    })
    assert v["passed"] is False
    assert any("exit code 2" in x for x in v["violations"]) or v["evidence"]["stdout_summary"]


def test_verify_code_requires_code_or_file(tools):
    assert "error" in tools.verify_code({})


# --------------------------------------------------------------------------- #
# check_budget 决策矩阵
# --------------------------------------------------------------------------- #
def test_check_budget_allow_then_recall_first_then_halt(tools):
    a1 = tools.check_budget({
        "task_id": "t1", "action_type": "llm_call", "attempt_count": 1,
        "last_error_signature": "err_x",
    })
    assert a1["decision"] == "allow" and a1["suggested_model_tier"] == "standard"

    a2 = tools.check_budget({
        "task_id": "t1", "action_type": "retry", "attempt_count": 2,
        "last_error_signature": "err_x",
    })
    assert a2["decision"] == "recall_first"
    assert a2["suggested_model_tier"] == "none"

    a3 = tools.check_budget({
        "task_id": "t1", "action_type": "retry", "attempt_count": 3,
        "last_error_signature": "err_x",
    })
    assert a3["decision"] == "halt"
    assert a3["max_retries_left"] == 0
    assert a3["entropy_score"] > a1["entropy_score"]


def test_check_budget_budget_exhausted_halts(tools):
    r = tools.check_budget({
        "task_id": "t2", "action_type": "llm_call", "attempt_count": 1,
        "estimated_tokens": 5000, "remaining_budget_tokens": 1000,
    })
    assert r["decision"] == "halt"
    assert r["budget_left_tokens"] == 0


def test_check_budget_downgrade_when_expensive_relative_to_budget(tools):
    r = tools.check_budget({
        "task_id": "t3", "action_type": "llm_call", "attempt_count": 1,
        "estimated_tokens": 600, "remaining_budget_tokens": 1000,
    })
    assert r["decision"] == "downgrade"
    assert r["suggested_model_tier"] == "small"


def test_check_budget_explore_suggests_reasoning(tools):
    r = tools.check_budget({"task_id": "t4", "action_type": "explore", "attempt_count": 1})
    assert r["decision"] == "allow" and r["suggested_model_tier"] == "reasoning"


def test_check_budget_diff_signature_resets_streak(tools):
    tools.check_budget({"task_id": "t5", "action_type": "llm_call", "attempt_count": 1, "last_error_signature": "err_a"})
    r = tools.check_budget({"task_id": "t5", "action_type": "llm_call", "attempt_count": 2, "last_error_signature": "err_b"})
    assert r["decision"] == "allow"


def test_check_budget_validation(tools):
    assert "error" in tools.check_budget({"task_id": "", "action_type": "llm_call", "attempt_count": 1})
    assert "error" in tools.check_budget({"task_id": "t", "action_type": "bogus", "attempt_count": 1})
    assert "error" in tools.check_budget({"task_id": "t", "action_type": "llm_call", "attempt_count": 0})


# --------------------------------------------------------------------------- #
# recall / report 校验与过滤
# --------------------------------------------------------------------------- #
def test_recall_validates_and_filters_env(tools):
    assert "error" in tools.recall_experience({"query": "", "env": ENV})
    assert "error" in tools.recall_experience({"query": "x", "env": {"os_name": "linux"}})

    ev = {"passed": True, "validator_version": "v", "command_or_check": "pytest", "sandbox_policy_passed": True}
    cid = record_one(tools, evidence=ev)["capsule_id"]
    tools.report_outcome({"capsule_id": cid, "outcome": "success", "agent": "cursor"})

    win = {"os_name": "windows", "python_version": "3.12"}
    q = tools.recall_experience({"query": "import broke after package move", "env": win})
    assert q["matched"] is False
    # 同 major 不同 minor → compatible，带 env_warning，recommendation 降为 verify_before_use
    q2 = tools.recall_experience({"query": "import broke after package move",
                                  "env": {"os_name": "linux", "python_version": "3.11"}})
    assert q2["matched"] is True
    assert q2["capsules"][0]["env_warning"] == "env_compat=compatible"
    assert q2["recommendation"] == "verify_before_use"


def test_recall_min_reputation_and_top_k(tools):
    ev = {"passed": True, "validator_version": "v", "command_or_check": "pytest", "sandbox_policy_passed": True}
    cid = record_one(tools, evidence=ev)["capsule_id"]
    tools.report_outcome({"capsule_id": cid, "outcome": "success", "agent": "cursor"})
    q = tools.recall_experience({
        "query": "import broke after package move", "env": ENV,
        "min_reputation": 0.9, "top_k": 10,
    })
    assert q["matched"] is False


def test_report_outcome_validates(tools):
    assert "error" in tools.report_outcome({"capsule_id": "x", "outcome": "success"})
    assert "error" in tools.report_outcome({"capsule_id": "missing", "outcome": "success", "agent": "cursor"})
    assert "error" in tools.report_outcome({"capsule_id": "x", "outcome": "weird", "agent": "cursor"})


def test_dispatch_unknown_and_error_isolation(tools):
    assert "error" in tools.dispatch("nope", {})
    assert "error" in tools.dispatch("recall_experience", {})
