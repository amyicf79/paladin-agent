"""check_budget 接入真实 MetacognitionGate + EntropyBudget 的集成测试。"""
import pytest

from paladin.experience.mcp_tools import PaladinTools
from paladin.experience.store import CapsuleStore
from paladin.gating import budget_bridge

ENV = {"os_name": "linux", "python_version": "3.12", "runtime_mode": "stdlib"}
TASK = "import broke after package move"


@pytest.fixture
def tools(tmp_path):
    budget_bridge.clear_signal_caches()
    yield PaladinTools(CapsuleStore(tmp_path / "capsules"), cwd=str(tmp_path))
    budget_bridge.clear_signal_caches()


def _record_with_evidence(tools):
    return tools.record_experience({
        "trigger_pattern": TASK,
        "error_signature": "err_abc123",
        "solution_summary": "rewrite relative imports to absolute",
        "solution_steps": ["find file", "resolve target", "rewrite"],
        "patch_or_snippet": "from ..codegen import x -> from paladin.core.codegen import x",
        "env": ENV,
        "source_agent": "paladin",
        "evidence": {
            "passed": True,
            "validator_version": "paladin-test/2.0",
            "command_or_check": "pytest",
            "sandbox_policy_passed": True,
        },
    })


def _promote(tools, capsule_id, agent="cursor"):
    tools.report_outcome({"capsule_id": capsule_id, "outcome": "success", "agent": agent})


def test_check_budget_attaches_real_signals_on_empty_store(tools):
    r = tools.check_budget({
        "task_id": "b1", "action_type": "llm_call", "attempt_count": 1,
        "task_signature": TASK,
    })
    # 首次尝试：门控否决只作信号，不抢走启发式 allow 的决策权
    assert r["decision"] == "allow"

    meta = r["metacognition"]
    assert meta["available"] is True
    assert meta["allow"] is False
    assert meta["zone"] == "missing"
    assert meta["recommended_path"] == "human"

    health = r["store_health"]
    assert health["available"] is True
    assert health["total_experiences"] == 0
    assert health["entropy_score"] == 0.0
    assert "degraded" not in r


def test_gate_denial_escalates_second_attempt_to_recall_first(tools):
    r = tools.check_budget({
        "task_id": "b2", "action_type": "llm_call", "attempt_count": 2,
        "task_signature": TASK,
    })
    assert r["decision"] == "recall_first"
    assert r["suggested_model_tier"] == "none"
    assert "元认知门控" in r["reason"]


def test_hard_budget_halt_still_beats_gate_denial(tools):
    r = tools.check_budget({
        "task_id": "b3", "action_type": "llm_call", "attempt_count": 2,
        "task_signature": TASK,
        "estimated_tokens": 5000, "remaining_budget_tokens": 1000,
    })
    assert r["decision"] == "halt"
    assert r["budget_left_tokens"] == 0


def test_gate_allows_after_cross_agent_promotion(tools):
    rec = _record_with_evidence(tools)
    _promote(tools, rec["capsule_id"])
    budget_bridge.clear_signal_caches()

    r = tools.check_budget({
        "task_id": "b4", "action_type": "llm_call", "attempt_count": 2,
        "task_signature": TASK,
    })
    meta = r["metacognition"]
    assert meta["available"] is True
    assert meta["allow"] is True
    assert meta["zone"] == "proficient"
    assert r["decision"] == "allow"

    health = r["store_health"]
    assert health["available"] is True
    assert health["total_experiences"] == 1
    assert health["diversity_score"] == 1.0
    assert health["coverage_score"] == 1.0
    assert health["entropy_score"] > 0
    assert health["decay_count"] == 0  # UTC 时间戳不应被误判为衰退


def test_quarantine_capsule_counted_but_not_usable_coverage(tools):
    _record_with_evidence(tools)  # 未跨 Agent 复现 → 仍是 QUARANTINE
    r = tools.check_budget({"task_id": "b5", "action_type": "explore", "attempt_count": 1})

    health = r["store_health"]
    assert health["available"] is True
    assert health["total_experiences"] == 1
    # 隔离胶囊不进入可召回索引 → 覆盖率与熵为 0 属预期
    assert health["coverage_score"] == 0.0
    assert health["entropy_score"] == 0.0
    assert "metacognition" not in r  # 未传 task_signature 时不调用门控


def test_signals_are_cached_within_ttl(tools):
    r1 = tools.check_budget({"task_id": "c1", "action_type": "explore", "attempt_count": 1,
                             "task_signature": TASK})
    r2 = tools.check_budget({"task_id": "c2", "action_type": "explore", "attempt_count": 1,
                             "task_signature": TASK})
    assert r1["store_health"]["cached"] is False
    assert r2["store_health"]["cached"] is True
    assert r2["metacognition"]["cached"] is True


def test_check_budget_falls_back_when_core_modules_fail(tools, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("injected failure")

    monkeypatch.setattr(
        "paladin.gating.metacognition_gate.MetacognitionGate.assess", boom
    )
    monkeypatch.setattr(
        "paladin.gating.entropy_budget.EntropyBudget.compute_entropy", boom
    )
    budget_bridge.clear_signal_caches()

    r = tools.check_budget({
        "task_id": "b6", "action_type": "llm_call", "attempt_count": 2,
        "task_signature": TASK,
    })
    # 核心模块全挂：退回纯启发式 allow，不抛异常、不阻断门禁
    assert r["decision"] == "allow"
    assert r["metacognition"]["available"] is False
    assert "RuntimeError" in r["metacognition"]["error"]
    assert r["store_health"]["available"] is False
    assert "RuntimeError" in r["store_health"]["error"]
    assert any(x.startswith("metacognition_gate:") for x in r["degraded"])
    assert any(x.startswith("entropy_budget:") for x in r["degraded"])


@pytest.mark.parametrize("args", [
    {"task_id": "v", "action_type": "llm_call", "attempt_count": -1},
    {"task_id": "v", "action_type": "llm_call", "attempt_count": "abc"},
    {"task_id": "v", "action_type": "llm_call", "attempt_count": True},
    {"task_id": "v", "action_type": "llm_call", "attempt_count": 1, "estimated_tokens": -5},
    {"task_id": "v", "action_type": "llm_call", "attempt_count": 1, "remaining_budget_tokens": -1},
    {"task_id": "v", "action_type": "llm_call", "attempt_count": 1, "remaining_budget_tokens": "x"},
    {"task_id": "v", "action_type": "llm_call", "attempt_count": 1, "risk_level": "extreme"},
    {"task_id": "v", "action_type": "llm_call", "attempt_count": 1, "task_signature": 123},
])
def test_check_budget_strict_input_validation(tools, args):
    assert "error" in tools.check_budget(args)
