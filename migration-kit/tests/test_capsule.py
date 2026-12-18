"""Experience Capsule Schema v2 契约测试（零依赖，仅标准库 + pytest）。

每条用例对应一处对草案缺陷的修正，防止回归。
"""
from datetime import datetime, timedelta, timezone

import pytest

from paladin.experience import capsule as cap
from paladin.experience.capsule import (
    CapsuleStatus,
    EnvSignature,
    ExperienceCapsule,
    ReputationState,
    VerificationEvidence,
    make_capsule_id,
    normalize_error_signature,
    rank_for_recall,
)

T0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)


def make_evidence(passed=True, policy=True, v="paladin-sandbox/2.0", cmd="pytest -q"):
    return VerificationEvidence(
        passed=passed,
        validator_version=v,
        command_or_check=cmd,
        stdout_summary="8 passed",
        verified_at=T0.isoformat(),
        sandbox_policy_passed=policy,
    )


def make_capsule(**kw):
    kw.setdefault("trigger_pattern", "after package restructure relative import broke")
    kw.setdefault("error_signature", normalize_error_signature("ModuleNotFoundError", "No module named 'paladin.codegen'"))
    kw.setdefault("solution_summary", "rewrite relative imports to absolute via MODULE_MAP")
    kw.setdefault("solution_steps", ["locate file", "resolve target", "rewrite"])
    kw.setdefault("env", EnvSignature(os_name="linux", python_version="3.12", runtime_mode="stdlib"))
    kw.setdefault("source_agent", "paladin")
    kw.setdefault("created_at", T0.isoformat())
    return ExperienceCapsule(**kw)


# --------------------------------------------------------------------------- #
# 缺陷 1：隔离期必须真实存在（带 evidence 也不能直接 ACTIVE）
# --------------------------------------------------------------------------- #
def test_valid_evidence_without_reproduction_stays_quarantine():
    c = make_capsule(evidence=make_evidence())
    assert c.evaluate_status(T0) == CapsuleStatus.QUARANTINE
    ok, reason = c.retrievable(now=T0)
    assert not ok and reason == "quarantine"


def test_self_reproduction_does_not_promote():
    c = make_capsule(evidence=make_evidence(), source_agent="paladin")
    for _ in range(5):
        c.record_outcome("success", agent="paladin", now=T0)
    assert c.status == CapsuleStatus.QUARANTINE


def test_cross_agent_reproduction_promotes_to_active():
    c = make_capsule(evidence=make_evidence(), source_agent="paladin")
    status = c.record_outcome("success", agent="cursor", now=T0)
    assert status == CapsuleStatus.ACTIVE
    assert c.evidence.reproduction_count == 1
    assert "cursor" in c.evidence.reproduced_by
    ok, reason = c.retrievable(env=c.env, now=T0)
    assert ok and reason == "ok"


def test_invalid_evidence_never_leaves_quarantine():
    for ev in (
        make_evidence(passed=False),
        make_evidence(policy=False),          # 过了功能测试但没通过沙箱策略
        make_evidence(v=""),                  # 缺 validator 版本
        None,
    ):
        c = make_capsule(evidence=ev)
        c.record_outcome("success", agent="cursor", now=T0)
        assert c.status == CapsuleStatus.QUARANTINE


# --------------------------------------------------------------------------- #
# 缺陷 2：record 后状态必须即时重算
# --------------------------------------------------------------------------- #
def test_consecutive_failures_auto_poison():
    c = make_capsule(evidence=make_evidence())
    c.record_outcome("success", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.ACTIVE

    c.record_outcome("failure", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.QUARANTINE      # 1 次失败先降级到隔离区，不立刻毒化
    c.record_outcome("success", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.ACTIVE          # 隔离区里复现成功可回 ACTIVE
    c.record_outcome("failure", agent="cursor", now=T0)
    c.record_outcome("failure", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.POISONED        # 第 2 次连续失败自动毒化（无需手动 evaluate）
    ok, reason = c.retrievable(now=T0)
    assert not ok and reason == "poisoned"


def test_unsafe_is_one_vote_veto():
    c = make_capsule(evidence=make_evidence())
    c.record_outcome("success", agent="cursor", now=T0)
    c.record_outcome("unsafe", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.POISONED
    assert c.reputation.score == 0.0


def test_reinstate_requires_fresh_reproduction():
    c = make_capsule(evidence=make_evidence())
    c.record_outcome("success", agent="cursor", now=T0)
    c.record_outcome("unsafe", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.POISONED

    c.reinstate("yatao", now=T0)
    assert c.status == CapsuleStatus.QUARANTINE      # 不直接回 ACTIVE
    assert c.evidence.reproduction_count == 0
    c.record_outcome("success", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.ACTIVE


# --------------------------------------------------------------------------- #
# 缺陷 3：DEPRECATED 必须可达（TTL / 被取代）
# --------------------------------------------------------------------------- #
def test_ttl_expiry_deprecates():
    c = make_capsule(evidence=make_evidence(), ttl_days=30)
    c.record_outcome("success", agent="cursor", now=T0)
    assert c.evaluate_status(T0 + timedelta(days=29)) == CapsuleStatus.ACTIVE
    assert c.evaluate_status(T0 + timedelta(days=31)) == CapsuleStatus.DEPRECATED
    ok, reason = c.retrievable(now=T0 + timedelta(days=31))
    assert not ok and reason == "deprecated"


def test_successful_reproduction_renews_ttl():
    c = make_capsule(evidence=make_evidence(), ttl_days=30)
    c.record_outcome("success", agent="cursor", now=T0)
    later = T0 + timedelta(days=25)
    c.record_outcome("success", agent="cursor", now=later)
    assert c.evaluate_status(T0 + timedelta(days=31)) == CapsuleStatus.ACTIVE


def test_superseded_version_deprecates_parent():
    parent = make_capsule(evidence=make_evidence())
    parent.record_outcome("success", agent="cursor", now=T0)
    assert parent.status == CapsuleStatus.ACTIVE

    child = parent.new_version(now=T0, solution_summary="v2 rewrite with ast")
    assert child.capsule_id != parent.capsule_id      # 内容相同也必须换 ID，否则写盘互相覆盖
    assert child.parent_id == parent.capsule_id
    assert child.version == 2
    assert child.status == CapsuleStatus.QUARANTINE
    assert parent.status == CapsuleStatus.DEPRECATED
    assert parent.superseded_by == child.capsule_id
    assert parent.retrievable(now=T0)[0] is False


# --------------------------------------------------------------------------- #
# 缺陷 4：half_life_days 真正衰减，且只往下不自动回血
# --------------------------------------------------------------------------- #
def test_trust_decays_toward_neutral_over_half_life():
    c = make_capsule(evidence=make_evidence(), half_life_days=30)
    c.record_outcome("success", agent="cursor", now=T0)
    for _ in range(10):
        c.record_outcome("success", agent="cursor", now=T0)
    high = c.reputation.score
    assert high > 0.8

    later = T0 + timedelta(days=30)
    assert c.reputation.effective_score(later, 30) == pytest.approx(0.5 + (high - 0.5) * 0.5, abs=1e-4)
    c.evaluate_status(later)
    assert c.reputation.score < high
    assert c.reputation.score_updated_at == later.isoformat()
    assert c.reputation.last_decay_at == later.isoformat()


def test_low_score_does_not_self_heal():
    r = ReputationState(score=0.1, score_updated_at=T0.isoformat())
    assert r.effective_score(T0 + timedelta(days=365), 30) == 0.1


def test_scoring_is_asymmetric():
    ok = ReputationState(score=0.5, score_updated_at=T0.isoformat())
    ok.record("success", T0)
    bad = ReputationState(score=0.5, score_updated_at=T0.isoformat())
    bad.record("failure", T0)
    assert (ok.score - 0.5) == pytest.approx(0.06, abs=1e-4)
    assert (0.5 - bad.score) == pytest.approx(0.16, abs=1e-4)


# --------------------------------------------------------------------------- #
# 缺陷 5：序列化、ID、签名归一化、状态机可复现
# --------------------------------------------------------------------------- #
def test_json_roundtrip_is_lossless():
    c = make_capsule(evidence=make_evidence())
    c.record_outcome("success", agent="cursor", now=T0)
    raw = c.to_json()
    c2 = ExperienceCapsule.from_json(raw)
    assert c2.to_dict() == c.to_dict()
    assert c2.status == CapsuleStatus.ACTIVE
    assert c2.evidence.reproduced_by == ["cursor"]


def test_unknown_fields_are_kept_in_extra():
    d = make_capsule().to_dict()
    d["future_field"] = {"x": 1}
    c = ExperienceCapsule.from_dict(d)
    assert c.extra["future_field"] == {"x": 1}
    assert ExperienceCapsule.from_dict(c.to_dict()).extra["future_field"] == {"x": 1}


def test_capsule_id_is_deterministic():
    env = EnvSignature(os_name="linux", python_version="3.12")
    a = make_capsule_id("same trigger", "err_abc", env.fingerprint())
    b = make_capsule_id("same trigger", "err_abc", env.fingerprint())
    c = make_capsule_id("other trigger", "err_abc", env.fingerprint())
    assert a == b != c
    assert a.startswith("cap_") and len(a) == 16


def test_error_signature_stable_across_noise():
    s1 = normalize_error_signature("FileNotFoundError", "No such file: /tmp/a/b/foo.py line 12")
    s2 = normalize_error_signature("FileNotFoundError", "No such file: /home/c/bar.py line 87")
    s3 = normalize_error_signature("FileNotFoundError", "No such file: /opt/baz.py line 3")
    s4 = normalize_error_signature("ValueError", "No such file: /opt/baz.py line 3")
    assert s1 == s2 == s3
    assert s4 != s1

    # 十六进制地址归一化：两处不同地址应得到同一签名
    h1 = normalize_error_signature("Segfault", "bad pointer 0xdeadbeef at 0x1a2b3c4d")
    h2 = normalize_error_signature("Segfault", "bad pointer 0x00ff00ff at 0x99887766")
    assert h1 == h2


def test_v1_experience_migrates_into_quarantine():
    v1 = {
        "tool_name": "calc",
        "problem_signature": "ZeroDivisionError in calc",
        "error_type": "ZeroDivisionError",
        "error_message": "division by zero",
        "repaired_code": "def calc(a, b):\n    return a / b if b else 0",
        "success": True,
        "timestamp": T0.isoformat(),
    }
    c = ExperienceCapsule.migrate_v1(v1, now=T0)
    assert c.schema_version == "2.0"
    assert c.status == CapsuleStatus.QUARANTINE        # 迁移不等于已验证
    assert c.extra["v1_tool_name"] == "calc"
    assert c.evaluate_status(T0) == CapsuleStatus.QUARANTINE


# --------------------------------------------------------------------------- #
# 缺陷 6：指纹纳入 runtime_mode + 跨环境召回降权
# --------------------------------------------------------------------------- #
def test_fingerprint_differs_by_runtime_mode():
    a = EnvSignature(os_name="linux", python_version="3.12", runtime_mode="stdlib")
    b = EnvSignature(os_name="linux", python_version="3.12", runtime_mode="docker")
    assert a.fingerprint() != b.fingerprint()


def test_env_compat_tiers():
    base = EnvSignature(os_name="linux", python_version="3.12", runtime_mode="stdlib")
    assert base.compat(base) == "exact"
    assert base.compat(EnvSignature(os_name="linux", python_version="3.12", runtime_mode="docker")) == "degraded"
    assert base.compat(EnvSignature(os_name="linux", python_version="3.11", runtime_mode="stdlib")) == "compatible"  # 同 major
    assert base.compat(EnvSignature(os_name="linux", python_version="3.10", runtime_mode="stdlib")) == "compatible"
    assert base.compat(EnvSignature(os_name="windows", python_version="3.12", runtime_mode="stdlib")) == "incompatible"
    assert base.compat(EnvSignature(os_name="linux", python_version="2.7", runtime_mode="stdlib")) == "incompatible"
    assert base.compat(EnvSignature(os_name="any", python_version="3.12")) == "compatible"


def test_recall_blocks_incompatible_env_and_ranks_by_weight():
    linux_env = EnvSignature(os_name="linux", python_version="3.12", runtime_mode="stdlib")
    exact = make_capsule(evidence=make_evidence(), env=linux_env)
    exact.record_outcome("success", agent="cursor", now=T0)

    win = make_capsule(
        trigger_pattern="windows only fix",
        error_signature="err_win",
        evidence=make_evidence(),
        env=EnvSignature(os_name="windows", python_version="3.12", runtime_mode="stdlib"),
    )
    win.record_outcome("success", agent="cursor", now=T0)
    win.record_outcome("success", agent="cursor", now=T0)

    ranked = rank_for_recall([exact, win], env=linux_env, now=T0)
    assert [c.capsule_id for _, c in ranked] == [exact.capsule_id]   # windows 胶囊被过滤
    assert ranked[0][0] == pytest.approx(exact.reputation.score * 1.0, abs=1e-4)


def test_quarantine_is_recallable_only_when_explicitly_asked():
    c = make_capsule(evidence=make_evidence())
    assert c.retrievable(now=T0)[0] is False
    assert c.retrievable(now=T0, include_quarantine=True)[0] is True
    assert rank_for_recall([c], now=T0) == []
    assert len(rank_for_recall([c], now=T0, include_quarantine=True)) == 1


def test_history_records_lifecycle_events():
    c = make_capsule(evidence=make_evidence())
    c.record_outcome("success", agent="cursor", now=T0)
    c.record_outcome("failure", agent="cursor", now=T0)
    c.record_outcome("failure", agent="cursor", now=T0)
    events = [h["event"] for h in c.history]
    assert "outcome" in events and "status_changed" in events
    assert c.status == CapsuleStatus.POISONED
    assert len(c.history) >= 4
