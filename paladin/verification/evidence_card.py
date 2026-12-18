"""证据卡：把核验结果渲染成可直接注入上下文的文本块。

判决（verdict）可以被忽略，证据（带来源、时间、边界）一旦进入上下文就必须面对。
本模块只做格式化，不做判定；零依赖。

三态各有一张卡：
  verified   —— 列出支撑证据 + 来源/时间，并附「支撑 ≠ 为真」的边界提示
  unverified —— 明确说出缺什么（没来源 / 哪个原子没被支撑），不表态真假
  blocked    —— 列出明确反证，提示修正
"""
from __future__ import annotations

from typing import Any, Dict, List

from .claim import ClaimResult, ClaimStatus

_VERDICT_LABEL = {
    ClaimStatus.VERIFIED: "已核实（有来源支撑）",
    ClaimStatus.UNVERIFIED: "未核实（留白，非判定为假）",
    ClaimStatus.BLOCKED: "已证伪（有明确反证）",
}


def _lines(evidence: List[str], limit: int) -> List[str]:
    out = []
    for e in evidence[:limit]:
        out.append(f"  - {e}")
    if len(evidence) > limit:
        out.append(f"  - … 另有 {len(evidence) - limit} 条")
    return out


def render(result: ClaimResult, *, max_evidence: int = 6) -> str:
    """把一条 ClaimResult 渲染成证据卡文本。"""
    label = _VERDICT_LABEL.get(result.status, "未知状态")
    claim = result.claim
    text = claim.get("text")
    if text is None:
        kind = claim.get("kind", "?")
        text = f"{kind}: " + ", ".join(
            f"{k}={v}" for k, v in claim.items() if k != "kind"
        )
    source = claim.get("source_text") or claim.get("source_ref")

    out: List[str] = [
        f"[证据卡] {label}",
        f"断言: {text}",
        f"核验器: {result.adapter}",
    ]
    if source:
        out.append(f"来源: {str(source)[:400]}")
    if result.evidence:
        out.append("依据:")
        out.extend(_lines(list(result.evidence), max_evidence))
    if result.reason:
        out.append(f"说明: {result.reason}")

    if result.status is ClaimStatus.VERIFIED:
        out.append("边界: 来源支撑 ≠ 事实为真；真伪仍需检索或人工确认。")
    elif result.status is ClaimStatus.UNVERIFIED:
        out.append("边界: 未核实不是否定；补齐来源或可核对原子后再判。")
    else:
        out.append("边界: 有明确反证，引用前必须修正或撤回该断言。")
    if result.degraded:
        out.append("注意: 核验器降级（异常），结论仅供参考。")
    return "\n".join(out)


def render_many(results: List[ClaimResult], *, max_evidence: int = 6) -> str:
    """多条证据卡拼成一个上下文块。"""
    if not results:
        return "[证据卡] 无核验记录"
    return "\n\n".join(render(r, max_evidence=max_evidence) for r in results)
