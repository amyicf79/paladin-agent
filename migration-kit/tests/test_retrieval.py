"""检索编排测试：注入协议、三态、降级、多来源拼接、出处回显。"""
from __future__ import annotations

from pathlib import Path

from paladin.verification import (
    ClaimStatus,
    RetrievedSource,
    research_claim,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ok(*pairs):
    """返回一个假检索器：按调用顺序吐出来源。"""
    items = list(pairs)
    calls = []

    def retriever(query: str, limit: int):
        calls.append((query, limit))
        return [RetrievedSource(text=t, ref=r) for t, r in items]

    retriever.calls = calls  # type: ignore[attr-defined]
    return retriever


def test_verified_when_source_supports_atoms():
    r = research_claim(
        "公司成立于 1999 年",
        _ok(("该公司成立于 1999 年，总部在深圳。", "tdoc://A1")),
        root=REPO_ROOT,
    )
    assert r.status is ClaimStatus.VERIFIED
    assert r.adapter == "retrieval+source_grounding"
    assert r.raw["retrieved_count"] == 1
    assert any("tdoc://A1" in e for e in r.evidence)


def test_blocked_when_source_contradicts():
    r = research_claim(
        "公司成立于 1999 年",
        _ok(("公司成立于 2003 年。", "tdoc://A2")),
        root=REPO_ROOT,
    )
    assert r.status is ClaimStatus.BLOCKED
    assert not r.passed


def test_unverified_when_no_atoms_in_claim():
    r = research_claim("天空是蓝色的", _ok(("一段无关文本 42%", "tdoc://B1")), root=REPO_ROOT)
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.passed  # unverified 不拦截


def test_unverified_when_retriever_is_none():
    r = research_claim("成立于 1999 年", None, root=REPO_ROOT)
    assert r.status is ClaimStatus.UNVERIFIED
    assert "no retriever" in r.reason
    assert r.degraded is False


def test_unverified_when_retriever_returns_empty():
    r = research_claim("成立于 1999 年", lambda q, n: [], root=REPO_ROOT)
    assert r.status is ClaimStatus.UNVERIFIED
    assert "no usable sources" in r.reason
    assert r.raw["retrieved_count"] == 0


def test_degraded_unverified_when_retriever_raises():
    def boom(query, limit):
        raise RuntimeError("connector offline")

    r = research_claim("成立于 1999 年", boom, root=REPO_ROOT)
    assert r.status is ClaimStatus.UNVERIFIED
    assert r.degraded is True
    assert "connector offline" in r.reason


def test_accepts_dict_sources_from_bridge_json():
    def retriever(query, limit):
        return [{
            "text": "成立于 1999 年",
            "ref": "tdoc://C1",
            "content": "ignored because text wins",
        }]

    r = research_claim("公司成立于 1999 年", retriever, root=REPO_ROOT)
    assert r.status is ClaimStatus.VERIFIED
    assert r.raw["sources"][0]["ref"] == "tdoc://C1"


def test_wrapped_sources_dict():
    def retriever(query, limit):
        return {"sources": [{"text": "营收增长 30%", "ref": "tdoc://D1"}]}

    r = research_claim("营收增长 30%", retriever, root=REPO_ROOT)
    assert r.status is ClaimStatus.VERIFIED
    assert r.raw["retrieved_count"] == 1


def test_multi_source_merge_keeps_all_atoms():
    def retriever(query, limit):
        return [
            RetrievedSource(text="成立于 1999 年。", ref="doc-1"),
            RetrievedSource(text="营收增长 30%。", ref="doc-2"),
        ]

    r = research_claim("成立于 1999 年，营收增长 30%", retriever, root=REPO_ROOT)
    assert r.status is ClaimStatus.VERIFIED
    assert r.raw["retrieved_count"] == 2
    assert "1999" in r.claim["source_text"] and "30" in r.claim["source_text"]
    assert "doc-1" in r.claim["source_ref"] and "doc-2" in r.claim["source_ref"]


def test_limit_and_query_forwarded_to_retriever():
    fake = _ok(("成立于 1999 年", "doc"))
    research_claim("成立于 1999 年", fake, root=REPO_ROOT, limit=5)
    assert fake.calls == [("成立于 1999 年", 5)]


def test_as_of_override_and_merged_timestamp():
    def retriever(query, limit):
        return [RetrievedSource(text="成立于 1999 年。", ref="doc", as_of="2024-01")]

    r = research_claim("成立于 1999 年", retriever, root=REPO_ROOT, as_of="2026-12-18")
    assert r.claim["as_of"] == "2026-12-18"

    r2 = research_claim("成立于 1999 年", retriever, root=REPO_ROOT)
    assert r2.claim["as_of"] == "2024-01"


def test_empty_text_short_circuits_without_calling_retriever():
    fake = _ok(("成立于 1999 年", "doc"))
    r = research_claim("   ", fake, root=REPO_ROOT)
    assert r.status is ClaimStatus.UNVERIFIED
    assert fake.calls == []


def test_malformed_source_items_are_ignored():
    def retriever(query, limit):
        return [None, 42, "junk", {"no_text": "x"}, {"text": "成立于 1999 年", "ref": "ok"}]

    r = research_claim("成立于 1999 年", retriever, root=REPO_ROOT)
    assert r.status is ClaimStatus.VERIFIED
    assert r.raw["retrieved_count"] == 1
