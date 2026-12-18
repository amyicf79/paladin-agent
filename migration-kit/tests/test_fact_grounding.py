"""source_grounding 事实适配器：grounding ≠ truth，缺来源一律留白。"""
from __future__ import annotations

from pathlib import Path

from paladin.verification import ClaimStatus, verify_claim

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ground(text: str, source: str | None = None, **kw):
    claim = {"kind": "source_grounded", "text": text}
    if source is not None:
        claim["source_text"] = source
    claim.update(kw)
    return verify_claim(claim, root=REPO_ROOT)


# --------------------------------------------------------------------------- #
# 三态
# --------------------------------------------------------------------------- #
def test_grounded_fact_verified():
    r = _ground("公司成立于 1999 年", "该公司成立于 1999 年，总部在深圳。")
    assert r.status is ClaimStatus.VERIFIED
    assert r.passed is True
    assert any("1999年" in e for e in r.evidence)


def test_contradiction_blocked():
    r = _ground("公司成立于 1999 年", "公司成立于 2003 年。")
    assert r.status is ClaimStatus.BLOCKED
    assert r.passed is False
    assert any("2003年" in e for e in r.evidence)


def test_source_missing_atom_unverified_not_blocked():
    r = _ground("营收增长 30%", "本报告讨论了营收情况。")
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.passed is True
    assert any("30%" in e for e in r.evidence)


# --------------------------------------------------------------------------- #
# 交证据是硬约束
# --------------------------------------------------------------------------- #
def test_no_source_is_unverified():
    r = _ground("营收增长 30%")
    assert r.status is ClaimStatus.UNVERIFIED
    assert "no source_text" in r.reason


def test_empty_source_is_unverified():
    r = _ground("营收增长 30%", "   ")
    assert r.status is ClaimStatus.UNVERIFIED


def test_bare_fact_kind_still_has_no_adapter():
    """既有契约不能被破坏：裸 fact 没交来源 → no adapter，不是 blocked。"""
    r = verify_claim({"kind": "fact", "text": "公司成立于 1999 年"}, root=REPO_ROOT)
    assert r.status is ClaimStatus.UNVERIFIED
    assert "no adapter" in r.reason
    assert r.passed is True


# --------------------------------------------------------------------------- #
# 误报防线
# --------------------------------------------------------------------------- #
def test_same_number_different_context_not_verified():
    """数字相同但上下文不同（增长 vs 下降）不能算被支撑。"""
    r = _ground("营收增长 30%", "营收下降 30%。")
    assert r.status is ClaimStatus.UNVERIFIED


def test_qualitative_claim_unverified():
    r = _ground("公司表现良好", "公司表现良好，营收可观。")
    assert r.status is ClaimStatus.UNVERIFIED
    assert "no checkable atoms" in r.reason


def test_fullwidth_normalization():
    r = _ground("成立于１９９９年", "成立于1999年。")
    assert r.status is ClaimStatus.VERIFIED


def test_provenance_in_evidence():
    r = _ground(
        "成立于 1999 年", "成立于 1999 年。",
        source_ref="https://example.com/report", as_of="2026-12-18",
    )
    assert r.status is ClaimStatus.VERIFIED
    assert any("source_ref=" in e for e in r.evidence)
    assert any("as_of=" in e for e in r.evidence)


def test_multi_atom_all_matched():
    r = _ground(
        "2023 年营收 12 亿元", "2023 年营收 12 亿元，同比增长 8%。"
    )
    assert r.status is ClaimStatus.VERIFIED


def test_multi_atom_partial_unverified():
    r = _ground("2023 年营收 12 亿元", "2023 年营收显著增长。")
    assert r.status is ClaimStatus.UNVERIFIED


def test_registered_adapter_visible():
    from paladin.verification.claim import available_adapters

    assert "source_grounding" in available_adapters()


# --------------------------------------------------------------------------- #
# 回归：同值不同上下文写法不能误判为「明确反证」（真实腾讯文档踩到）
# 断言「肌酐检查值为 104」vs 表格「肌酐(CREA) | 104」——数值在来源里，
# 只是前缀写法不同；旧逻辑把别处日期数字当反证，误判 BLOCKED（把对的说成错的）。
# --------------------------------------------------------------------------- #
def test_same_value_different_context_not_blocked():
    source = (
        "| 检查项目 | 2026/01/13 | 2026/04/14 |\n"
        "| --- | --- | --- |\n"
        "| 肌酐 (CREA) | 104 μmol/L | 93 μmol/L | 下降了 |\n"
    )
    r = _ground("肌酐检查值为 104 μmol/L", source)
    assert r.status is not ClaimStatus.BLOCKED  # 绝不能把「对的」说成「明确反证」
    assert r.status is ClaimStatus.UNVERIFIED   # 数值在、上下文写法不同 -> 留白


def test_contradiction_still_blocked_when_value_absent():
    """同上下文、来源无该值时反证仍成立——保住 1999/2003 契约。"""
    r = _ground("公司成立于 1999 年", "公司成立于 2003 年。")
    assert r.status is ClaimStatus.BLOCKED
