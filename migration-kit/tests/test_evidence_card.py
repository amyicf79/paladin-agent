"""证据卡渲染与 verify-fact CLI：判决可忽略，证据必须被面对。"""
from __future__ import annotations

import json
from pathlib import Path

from paladin.verification import ClaimStatus, evidence_card, verify_claim
from paladin.verification.claim import ClaimResult

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ground(text: str, source: str | None, **kw):
    claim = {"kind": "source_grounded", "text": text}
    if source is not None:
        claim["source_text"] = source
    claim.update(kw)
    return verify_claim(claim, root=REPO_ROOT)


def test_verified_card_has_source_and_boundary():
    r = _ground("成立于 1999 年", "公司成立于 1999 年。")
    card = evidence_card.render(r)
    assert "已核实" in card
    assert "成立于 1999 年" in card
    assert "边界: 来源支撑 ≠ 事实为真" in card


def test_unverified_card_says_what_is_missing():
    r = _ground("营收增长 30%", "本报告讨论营收。")
    card = evidence_card.render(r)
    assert "未核实" in card
    assert "30%" in card
    assert "未核实不是否定" in card


def test_blocked_card_shows_counter_evidence():
    r = _ground("成立于 1999 年", "公司成立于 2003 年。")
    card = evidence_card.render(r)
    assert "已证伪" in card
    assert "2003年" in card
    assert "必须修正或撤回" in card


def test_provenance_rendered():
    r = _ground(
        "成立于 1999 年", "公司成立于 1999 年。",
        source_ref="doc-42", as_of="2026-01-01",
    )
    card = evidence_card.render(r)
    assert "doc-42" in card and "2026-01-01" in card


def test_render_many():
    a = _ground("成立于 1999 年", "公司成立于 1999 年。")
    b = _ground("成立于 1999 年", "公司成立于 2003 年。")
    card = evidence_card.render_many([a, b])
    assert card.count("[证据卡]") == 2


def test_degraded_flag():
    r = ClaimResult(ClaimStatus.UNVERIFIED, "x", {"kind": "text"}, degraded=True)
    assert "降级" in evidence_card.render(r)


def test_empty_render_many():
    assert "无核验记录" in evidence_card.render_many([])


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_verify_fact_card(monkeypatch, capsys):
    monkeypatch.setenv("PALADIN_VERIFY_TRACE", str(REPO_ROOT / ".test-trace-card.jsonl"))
    from paladin.cli import main

    rc = main([
        "verify-fact",
        "--text", "成立于 1999 年",
        "--source", "公司成立于 1999 年。",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert "[证据卡] 已核实" in out

    trace = REPO_ROOT / ".test-trace-card.jsonl"
    if trace.exists():
        trace.unlink()


def test_cli_verify_fact_json(capsys):
    from paladin.cli import main

    rc = main([
        "verify-fact", "--json",
        "--text", "成立于 1999 年",
        "--source", "公司成立于 1999 年。",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    data = json.loads(out)
    assert data["status"] == "verified"


def test_cli_verify_fact_bad_source_file(capsys):
    from paladin.cli import main

    rc = main([
        "verify-fact", "--text", "成立于 1999 年",
        "--source-file", str(REPO_ROOT / "does-not-exist.txt"),
    ])
    assert rc == 2
    assert "cannot read source file" in capsys.readouterr().err
