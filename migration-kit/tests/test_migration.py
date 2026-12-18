"""v1 -> v2 迁移层与 CapsuleStore 双读单写契约测试。"""
import json
from datetime import datetime, timezone

import pytest

from paladin.experience.capsule import (
    CapsuleStatus,
    EnvSignature,
    ExperienceCapsule,
    VerificationEvidence,
)
from paladin.experience.migration import (
    is_v2_record,
    migrate_record_files,
    migrate_record_to_v2,
)
from paladin.experience.store import CapsuleStore

T0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)


def v1_real_record():
    """仓库 experience_store.Experience 生成的真实文件形状。"""
    return {
        "tool_name": "calc",
        "problem_signature": "ZeroDivisionError when b == 0 in calc()",
        "original_code": "def calc(a, b):\n    return a / b",
        "repaired_code": "def calc(a, b):\n    return a / b if b else 0",
        "error_type": "ZeroDivisionError",
        "error_message": "division by zero",
        "timestamp": T0.isoformat(),
        "success": True,
    }


def v1_alias_record():
    return {
        "id": "1a2b3c4d5e",
        "problem": "import broke after package move",
        "solution": "rewrite relative imports",
        "steps": ["find file", "resolve target", "rewrite"],
        "code": "- from ..codegen import x\n+ from paladin.core.codegen import x",
        "error": "ModuleNotFoundError: No module named 'paladin.orchestration.codegen'",
    }


def active_capsule():
    c = ExperienceCapsule(
        trigger_pattern="import broke after package move",
        error_signature="err_abc123",
        solution_summary="rewrite relative imports",
        solution_steps=["find file", "resolve target", "rewrite"],
        env=EnvSignature(os_name="linux", python_version="3.12"),
        source_agent="paladin",
    )
    c.evidence = VerificationEvidence(
        passed=True, validator_version="paladin-sandbox/2.0",
        command_or_check="pytest -q", stdout_summary="8 passed",
        sandbox_policy_passed=True, verified_at=T0.isoformat(),
    )
    c.record_outcome("success", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.ACTIVE
    return c


def test_v1_real_fields_migrate_losslessly():
    c = migrate_record_to_v2(v1_real_record())
    assert c.schema_version == "2.0"
    assert c.status == CapsuleStatus.QUARANTINE          # 不伪造 active
    assert c.trigger_pattern == "ZeroDivisionError when b == 0 in calc()"
    assert c.error_signature.startswith("err_")
    assert c.solution_summary == "v1 修复记录 (ZeroDivisionError)"
    assert "a / b if b else 0" in c.patch_or_snippet
    assert c.extra["v1_tool_name"] == "calc"
    assert c.extra["migrated_from"] == "v1"
    # 真实 v1 字段不应被误丢进 legacy_fields
    assert "problem_signature" not in c.extra["legacy_fields"]
    assert "repaired_code" not in c.extra["legacy_fields"]


def test_v1_evidence_is_truthful_but_never_active():
    c = migrate_record_to_v2(v1_real_record())
    assert c.evidence is not None
    assert c.evidence.passed is True
    assert c.evidence.validator_version == "paladin-v1-migration"
    assert c.evidence.reproduction_count == 0
    assert c.evaluate_status(T0) == CapsuleStatus.QUARANTINE


def test_v1_alias_fields_migrate():
    c = migrate_record_to_v2(v1_alias_record())
    assert c.capsule_id == "cap_1a2b3c4d5e"
    assert c.trigger_pattern == "import broke after package move"
    assert c.solution_summary == "rewrite relative imports"
    assert c.solution_steps == ["find file", "resolve target", "rewrite"]
    # error 只有类型字符串，无 message，也应有稳定签名
    assert c.error_signature.startswith("err_")


def test_idempotent_and_v2_roundtrip_preserves_active():
    """关键回归：v2 记录过一遍 migrate 不得丢 evidence / 掉状态。"""
    active = active_capsule()
    raw = active.to_dict()
    assert is_v2_record(raw)
    again = migrate_record_to_v2(raw)
    assert again.to_dict() == active.to_dict()
    assert again.status == CapsuleStatus.ACTIVE
    assert again.evidence is not None and again.evidence.reproduced_by == ["cursor"]


def test_v1_migration_deterministic_id():
    a = migrate_record_to_v2(v1_real_record())
    b = migrate_record_to_v2(v1_real_record())
    assert a.capsule_id == b.capsule_id and a.capsule_id.startswith("cap_")


def test_unknown_legacy_fields_preserved():
    rec = v1_alias_record()
    rec["weird_field"] = {"k": 1}
    c = migrate_record_to_v2(rec)
    assert c.extra["legacy_fields"]["weird_field"] == {"k": 1}


def test_store_reads_v1_lazily_and_writes_v2(tmp_path):
    (tmp_path / "old_record.json").write_text(json.dumps(v1_real_record()), encoding="utf-8")
    store = CapsuleStore(tmp_path)
    caps = store.all()
    assert len(caps) == 1
    assert caps[0].status == CapsuleStatus.QUARANTINE
    # 不主动改盘：磁盘上还是 v1 原始内容
    on_disk = json.loads((tmp_path / "old_record.json").read_text(encoding="utf-8"))
    assert "schema_version" not in on_disk


def test_migrated_v1_can_be_promoted_by_cross_agent_reproduction(tmp_path):
    store = CapsuleStore(tmp_path)
    v1 = v1_real_record()
    v1["capsule_id"] = "cap_v1test0001"
    store.save(migrate_record_to_v2(v1))

    c = store.get("cap_v1test0001")
    assert c.status == CapsuleStatus.QUARANTINE
    c.record_outcome("success", agent="cursor", now=T0)
    assert c.status == CapsuleStatus.ACTIVE
    store.save(c)
    assert store.get("cap_v1test0001").status == CapsuleStatus.ACTIVE


def test_migrate_record_files_dry_run_then_apply(tmp_path):
    (tmp_path / "a_v1.json").write_text(json.dumps([v1_real_record()]), encoding="utf-8")
    (tmp_path / "b_v2.json").write_text(json.dumps([active_capsule().to_dict()]), encoding="utf-8")
    (tmp_path / "index.json").write_text(json.dumps([{"file": "a_v1.json"}]), encoding="utf-8")
    original = (tmp_path / "a_v1.json").read_text(encoding="utf-8")

    v1, v2, written = migrate_record_files(tmp_path, apply=False)
    assert (v1, v2, written) == (1, 1, [])
    assert (tmp_path / "a_v1.json").read_text(encoding="utf-8") == original

    v1, v2, written = migrate_record_files(tmp_path, apply=True)
    assert (v1, v2) == (1, 1)
    assert written == ["a_v1.json"]
    backup = tmp_path / "a_v1.json.v1.bak"
    assert backup.exists() and backup.read_text(encoding="utf-8") == original
    migrated = json.loads((tmp_path / "a_v1.json").read_text(encoding="utf-8"))[0]
    assert migrated["schema_version"] == "2.0"
    assert migrated["status"] == "quarantine"

    # 幂等：第二次跑应找不到 v1
    v1b, v2b, written_b = migrate_record_files(tmp_path, apply=True)
    assert (v1b, v2b, written_b) == (0, 2, [])



def test_cli_migrate_experience_dry_run_then_apply(tmp_path, capsys):
    from paladin.cli import main as cli_main

    raw = json.dumps(v1_real_record(), ensure_ascii=False)
    (tmp_path / "v1_record.json").write_text(raw, encoding="utf-8")

    # 默认 dry-run：只报告，不改盘
    assert cli_main(["migrate-experience", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and "v1 records to migrate : 1" in out
    assert (tmp_path / "v1_record.json").read_text(encoding="utf-8") == raw

    # --apply：先备份再原地升级
    assert cli_main(["migrate-experience", str(tmp_path), "--apply"]) == 0
    assert "APPLY" in capsys.readouterr().out
    assert (tmp_path / "v1_record.json.v1.bak").read_text(encoding="utf-8") == raw
    migrated = json.loads((tmp_path / "v1_record.json").read_text(encoding="utf-8"))
    assert migrated["schema_version"] == "2.0"
    assert migrated["status"] == "quarantine"

    # 不存在的目录返回 2（不静默成功）
    assert cli_main(["migrate-experience", str(tmp_path / "missing")]) == 2
