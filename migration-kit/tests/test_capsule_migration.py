"""v1 -> v2 兼容适配与声誉晋升/防毒熔断（2 条契约测试）。"""
from paladin.experience.capsule import (
    CapsuleStatus,
    VerificationEvidence,
    migrate_record_to_v2,
)


def test_v1_record_migrates_to_quarantine_without_losing_fields():
    """v1 旧记录无损迁到 v2：默认隔离、不伪造验证证据、未识别字段进 legacy_fields。"""
    v1_record = {
        "id": "legacy_42",
        "problem": "重组后 dispatcher 相对导入断链",
        "error": "ModuleNotFoundError: No module named 'paladin.orchestration.codegen'",
        "solution": "按 MODULE_MAP 改为绝对导入 from paladin.core.codegen import ...",
        "steps": ["定位相对导入", "按映射表重写"],
        "custom_note": "保留的旧扩展字段",
    }

    cap = migrate_record_to_v2(v1_record)

    assert cap.schema_version == "2.0"
    assert cap.capsule_id == "cap_legacy_42"
    assert cap.status is CapsuleStatus.QUARANTINE
    assert cap.evidence is None                      # 只认别名 error，不冒充验证证据
    assert cap.reputation.score == 0.5
    assert cap.env.tags == ["legacy-v1"]
    assert cap.error_signature.startswith("err_")
    assert cap.extra["migrated_from"] == "v1"
    assert cap.extra["legacy_fields"] == {"custom_note": "保留的旧扩展字段"}


def test_reputation_promotion_and_poison_circuit_breaker():
    """带证据 + 跨 Agent 复现成功后晋升 ACTIVE；连续 2 次 failure 熔断为 POISONED。"""
    v1_record = {
        "problem": "测试网出现假绿 skip",
        "solution": "将占位函数名对齐真实入口并将 pytest.skip 改为 pytest.fail",
    }
    cap = migrate_record_to_v2(v1_record)
    assert cap.status is CapsuleStatus.QUARANTINE
    assert cap.evidence is None

    ev = VerificationEvidence(
        passed=True,
        validator_version="paladin-sandbox/2.0",
        command_or_check="pytest tests/test_experience_store.py",
        stdout_summary="8 passed",
        sandbox_policy_passed=True,
    )

    # 1) 只有证据、来源 Agent 自报成功：仍隔离（不接受自我复现）
    assert cap.report_outcome("success", evidence=ev, agent="paladin-v1") is CapsuleStatus.QUARANTINE
    assert cap.reputation.score == 0.56              # 0.5 + 0.12 * (1 - 0.5)
    assert cap.reputation.success_count == 1

    # 2) 另一 Agent 复现成功 -> 独立复现成立，晋升 ACTIVE
    status = cap.report_outcome("success", agent="cursor")
    assert status is CapsuleStatus.ACTIVE
    assert cap.evidence.reproduction_count == 1
    assert "cursor" in cap.evidence.reproduced_by
    assert cap.reputation.consecutive_failures == 0

    # 3) 连续 2 次 failure -> 触发防毒熔断进入 POISONED
    cap.report_outcome("failure")
    assert cap.reputation.consecutive_failures == 1
    assert cap.reputation.score == 0.428              # 0.6128 - 0.22*0.6128 - 0.05
    assert cap.status is CapsuleStatus.QUARANTINE      # 跌破活跃线 0.45，退回隔离但未熔断

    final_status = cap.report_outcome("failure")
    assert final_status is CapsuleStatus.POISONED
    assert cap.reputation.consecutive_failures == 2
    assert cap.retrievable()[0] is False
