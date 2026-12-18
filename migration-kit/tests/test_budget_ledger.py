"""check_budget 真实扣费账本（BudgetLedger）的回归测试。

锁定「真实扣费记录」的核心承诺：
  * 跨调用累计估/实消耗，持久化（进程重启不丢）；
  * 调用方不传 remaining 时从账本续读并推算当前剩余，累计超支仍能 halt；
  * 写盘失败 fail-open，绝不阻断门禁决策；
  * 账本文件落在胶囊库目录之外，不污染库目录 mtime（否则误伤信号缓存）。
"""
import pytest

from paladin.experience.budget_ledger import BudgetLedger
from paladin.experience.mcp_tools import PaladinTools
from paladin.experience.store import CapsuleStore
from paladin.gating import budget_bridge


@pytest.fixture
def tools(tmp_path):
    budget_bridge.clear_signal_caches()
    yield PaladinTools(CapsuleStore(tmp_path / "capsules"), cwd=str(tmp_path))
    budget_bridge.clear_signal_caches()


def _call(tools, task_id, est, remaining=None, actual=None):
    args = {"task_id": task_id, "action_type": "llm_call", "attempt_count": 1, "estimated_tokens": est}
    if remaining is not None:
        args["remaining_budget_tokens"] = remaining
    if actual is not None:
        args["actual_tokens"] = actual
    return tools.check_budget(args)


def test_budget_ledger_accumulates_and_projects_remaining(tools):
    r1 = _call(tools, "acc", 300, remaining=1000)
    assert r1["accounting"]["spent_estimated"] == 300
    assert r1["budget_source"] == "caller"
    assert r1["budget_left_tokens"] == 700
    assert r1["accounting"]["remaining_budget"] == 700
    assert r1["accounting"]["persisted"] is True

    r2 = _call(tools, "acc", 300)
    assert r2["accounting"]["spent_estimated"] == 600
    assert r2["budget_source"] == "ledger"          # 续读
    assert r2["accounting"]["remaining_budget"] == 400  # 推算：1000 - 600

    r3 = _call(tools, "acc", 300)
    assert r3["decision"] == "downgrade"            # 300 > 400*0.5
    assert r3["accounting"]["remaining_budget"] == 100

    r4 = _call(tools, "acc", 300)
    assert r4["decision"] == "halt"                 # 累计耗尽：1000 < 1200
    assert r4["accounting"]["remaining_budget"] == 0
    assert r4["budget_left_tokens"] == 0


def test_budget_ledger_actual_vs_estimated_separate(tools):
    r = _call(tools, "act", 100, remaining=5000, actual=250)
    assert r["accounting"]["spent_estimated"] == 100
    assert r["accounting"]["spent_actual"] == 250


def test_budget_ledger_persists_across_instances(tmp_path):
    store = CapsuleStore(tmp_path / "capsules")
    tools1 = PaladinTools(store, cwd=str(tmp_path))
    _call(tools1, "persist", 700, remaining=1000)

    # 模拟进程重启：全新实例，从磁盘恢复账本
    tools2 = PaladinTools(CapsuleStore(tmp_path / "capsules"), cwd=str(tmp_path))
    r = _call(tools2, "persist", 0)
    assert r["accounting"]["spent_estimated"] == 700
    assert r["budget_source"] == "ledger"
    assert r["accounting"]["remaining_budget"] == 300  # 1000 - 700


def test_budget_ledger_file_lives_outside_store_dir(tmp_path):
    store_dir = tmp_path / "capsules"
    PaladinTools(CapsuleStore(store_dir), cwd=str(tmp_path)).check_budget(
        {"task_id": "pos", "action_type": "explore", "attempt_count": 1,
         "estimated_tokens": 10, "remaining_budget_tokens": 100}
    )
    # 账本在胶囊库目录之外，且库目录内无账本文件
    assert (tmp_path / ".paladin-budget-ledger.json").exists()
    assert not (store_dir / ".paladin-budget-ledger.json").exists()


def test_budget_ledger_fail_open_on_persist_error(tools, monkeypatch):
    # 写盘失败：门禁决策照常，persisted 标注 False
    monkeypatch.setattr(BudgetLedger, "_persist", lambda self: False)
    r = _call(tools, "fopen", 300, remaining=1000)
    assert r["decision"] == "allow"
    assert r["accounting"]["persisted"] is False
    assert r["accounting"]["spent_estimated"] == 300  # 内存态仍记账


@pytest.mark.parametrize("actual", [-1, "x", True])
def test_budget_ledger_rejects_bad_actual_tokens(tools, actual):
    r = tools.check_budget({
        "task_id": "bad", "action_type": "llm_call", "attempt_count": 1,
        "estimated_tokens": 1, "actual_tokens": actual,
    })
    assert "error" in r


def test_budget_ledger_remaining_projection_never_negative(tmp_path):
    ledger = BudgetLedger(tmp_path / "capsules")
    ledger.record("neg", action="llm_call", estimated_tokens=50, remaining=40)
    # 快照 40 已不足以覆盖累计 50 -> 推算剩余钳制为 0，不为负
    assert ledger.remaining("neg") == 0
