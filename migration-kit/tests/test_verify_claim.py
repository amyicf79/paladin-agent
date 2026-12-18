"""verify_claim 统一入口与内置适配器：三态、误报防线、同源复用。"""
from __future__ import annotations

from pathlib import Path

import pytest

from paladin.verification import ClaimStatus, verify_claim
from paladin.verification.claim import (
    AdapterResult,
    available_adapters,
    register_adapter,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run(claim, **kwargs):
    return verify_claim(claim, root=REPO_ROOT, **kwargs)


# --------------------------------------------------------------------------- #
# python_ast：复用 verify_code 规则
# --------------------------------------------------------------------------- #
def test_python_import_verified():
    r = _run({"kind": "python_import", "module": "paladin.gating.entropy_budget",
              "symbol": "EntropyBudget"})
    assert r.status is ClaimStatus.VERIFIED
    assert r.adapter == "python_ast"
    assert r.evidence and r.passed is True


def test_python_import_blocked_has_evidence():
    r = _run({"kind": "python_import", "module": "paladin.entropy_budget",
              "symbol": "EntropyBudget"})
    assert r.status is ClaimStatus.BLOCKED
    assert r.passed is False
    assert any("undefined_reference" in e for e in r.evidence)
    assert any("paladin.gating.entropy_budget" in e for e in r.evidence)


def test_python_import_missing_symbol_blocked():
    r = _run({"kind": "python_import", "module": "paladin.gating.metacognition_gate",
              "symbol": "decide"})
    assert r.status is ClaimStatus.BLOCKED
    assert any("has no symbol 'decide'" in e for e in r.evidence)


def test_python_code_claim():
    ok = _run({"kind": "python_code", "code": "from paladin.cli import main\n"})
    assert ok.status is ClaimStatus.VERIFIED
    bad = _run({"kind": "python_code", "code": "from paladin.nope import Thing\n"})
    assert bad.status is ClaimStatus.BLOCKED


def test_dynamic_module_stays_unverified_not_blocked():
    """stdlib 命名空间包静态拿不到导出时留白，不能当不存在。"""
    r = _run({"kind": "python_import", "module": "os", "symbol": "path"})
    assert r.status in (ClaimStatus.VERIFIED, ClaimStatus.UNVERIFIED)
    if r.status is ClaimStatus.UNVERIFIED:
        assert r.reason


# --------------------------------------------------------------------------- #
# repo_grep：CLI 子命令 / 路径 / 符号
# --------------------------------------------------------------------------- #
def test_cli_subcommand_verified():
    r = _run({"kind": "cli_subcommand", "subcommand": "seed-examples"})
    assert r.status is ClaimStatus.VERIFIED
    assert any("add_parser" in e for e in r.evidence)


def test_cli_subcommand_blocked():
    r = _run({"kind": "cli_subcommand", "subcommand": "validate"})
    assert r.status is ClaimStatus.BLOCKED
    assert r.passed is False
    assert r.evidence


def test_path_exists_verified_and_blocked():
    ok = _run({"kind": "path_exists", "path": "README.md"})
    assert ok.status is ClaimStatus.VERIFIED
    bad = _run({"kind": "path_exists", "path": "docs/never-exists.md"})
    assert bad.status is ClaimStatus.BLOCKED
    assert bad.evidence


def test_symbol_exists_verified_and_blocked():
    ok = _run({"kind": "symbol_exists", "path": "paladin/cli.py", "symbol": "main"})
    assert ok.status is ClaimStatus.VERIFIED
    bad = _run({"kind": "symbol_exists", "path": "paladin/cli.py", "symbol": "validate"})
    assert bad.status is ClaimStatus.BLOCKED


def test_out_of_scope_path_is_unverified():
    for path in ("/etc/passwd", "../secret", "a/../../secret"):
        r = _run({"kind": "path_exists", "path": path})
        assert r.status is ClaimStatus.UNVERIFIED, path
        assert r.reason


# --------------------------------------------------------------------------- #
# 三态契约 / 误报防线
# --------------------------------------------------------------------------- #
def test_fact_claim_is_unverified_without_adapter():
    r = _run({"kind": "fact", "text": "公司成立于 1999 年"})
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.passed is True
    assert "no adapter" in r.reason


def test_free_text_claim_is_unverified():
    r = _run("某文档里说过这句话")
    assert r.claim["kind"] == "text"
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.passed is True


def test_explicit_source_override():
    r = _run({"kind": "fact", "text": "anything"}, source="repo_grep")
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.adapter == "repo_grep"


def test_adapter_error_degrades_to_unverified():
    def boom(claim, root, policy):
        raise RuntimeError("adapter exploded")

    register_adapter("boom", boom, kinds=["boom_kind"])
    r = _run({"kind": "boom_kind"})
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.degraded is True
    assert "RuntimeError" in r.reason
    assert r.passed is True


def test_blocked_without_evidence_is_downgraded():
    def lazy(claim, root, policy):
        return AdapterResult(ClaimStatus.BLOCKED, evidence=[], reason="just vibes")

    register_adapter("lazy", lazy, kinds=["lazy_kind"])
    r = _run({"kind": "lazy_kind"})
    assert r.status is ClaimStatus.UNVERIFIED
    assert "downgraded" in r.reason
    assert r.passed is True


def test_to_dict_is_json_ready():
    r = _run({"kind": "path_exists", "path": "README.md"}).to_dict()
    assert r["status"] == "verified"
    assert r["passed"] is True
    assert isinstance(r["evidence"], list)
    assert isinstance(r["claim"], dict)


def test_builtin_adapters_registered():
    names = available_adapters()
    assert "python_ast" in names and "repo_grep" in names


def test_verify_claim_never_raises_on_bad_input():
    for claim in (None, 42, {}, {"kind": "python_import", "module": ""}):
        r = _run(claim)
        assert r.status is ClaimStatus.UNVERIFIED
        assert r.reason


# --------------------------------------------------------------------------- #
# 回归：source="auto" 是“按 kind 自动分派”哨兵，不是适配器名
# 契约/文档/CLI 都用 "auto"；曾因被当成注册表名而全部留白，门禁静默失效。
# --------------------------------------------------------------------------- #
def test_source_auto_is_sentinel_not_adapter_name():
    claim = {"kind": "python_import", "module": "paladin.verification.claim",
             "symbol": "verify_claim"}
    r_auto = _run(claim, source="auto")
    r_none = _run(claim)
    assert r_auto.status is ClaimStatus.VERIFIED
    assert r_auto.status == r_none.status


def test_source_auto_still_blocks_hallucination():
    claim = {"kind": "python_import", "module": "paladin.nonexistent_module_xyz",
             "symbol": "Foo"}
    r = _run(claim, source="auto")
    assert r.status is ClaimStatus.BLOCKED
    assert r.passed is False
