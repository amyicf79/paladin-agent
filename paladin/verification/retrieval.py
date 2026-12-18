"""检索编排：把「来源检索」与「来源核验」接成一条可注入的流水线。

    retriever(query, limit) -> [RetrievedSource, ...]   # 宿主提供，零依赖
    research_claim(text, retriever) -> ClaimResult       # 复用 source_grounding

为什么是注入式而不是直接调腾讯文档：
  - 核心库跑在 GitHub Actions（Python 3.10/3.11/3.12），没有票据、不该有网络依赖；
  - 检索源是可替换的策略（腾讯文档 / 网页 / 本地库 / 测试替身），协议与实现解耦；
  - CI 用一个返回固定来源的假检索器就能验证整条编排，真源不可用时也不阻塞。

铁律沿用 verify_claim：检索不到来源 = unverified（留白），绝不判 blocked。
检索器抛异常 = degraded + unverified，整条流水线不抛异常。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .claim import ClaimResult, ClaimStatus, verify_claim

# 检索器协议：输入查询串与期望条数，输出来源列表。宿主/测试按此签名实现。
# 返回 dict 也可（含 text/ref），便于跨语言桥接脚本直接把 JSON 喂进来。
Retriever = Callable[[str, int], Any]


@dataclass
class RetrievedSource:
    """一条检索命中的来源。text 必填；ref 是出处（文档名/URL/id），as_of 是时间点。"""
    text: str
    ref: str = ""
    as_of: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"text": self.text, "ref": self.ref, "as_of": self.as_of}


def _coerce_sources(raw: Any) -> List[RetrievedSource]:
    """把检索器的返回值统一成 RetrievedSource 列表；识别不了的条目丢弃不报错。"""
    if raw is None:
        return []
    if isinstance(raw, dict):
        # 单条来源，或 {"sources": [...]} 包装
        if isinstance(raw.get("sources"), list):
            raw = raw["sources"]
        else:
            raw = [raw]
    if isinstance(raw, str) or not hasattr(raw, "__iter__"):
        return []
    out: List[RetrievedSource] = []
    for item in raw:
        if isinstance(item, RetrievedSource):
            if item.text and item.text.strip():
                out.append(item)
            continue
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("content") or "").strip()
            if not text:
                continue
            out.append(RetrievedSource(
                text=text,
                ref=str(item.get("ref") or item.get("source_ref") or ""),
                as_of=str(item.get("as_of") or ""),
            ))
    return out


def _merge_sources(sources: List[RetrievedSource]) -> tuple:
    """把多条来源拼成一份 source_text + 出处串 + 时间点。

    grounding 适配器只认单份 source_text，这里做无损拼接：每条前加 [n] ref 标记，
    既保留可核对原子，又让证据卡能显示出处。
    """
    blocks: List[str] = []
    refs: List[str] = []
    as_ofs: List[str] = []
    for s in sources:
        # source_text 只放纯正文：任何编号/出处里的数字都会落进 grounding 数字
        # 原子的前缀窗口（12 字符），把 verified 错配或把 blocked 误降为
        # unverified。出处改由 source_ref 字段单独传（只进 prov，不参与原子匹配）。
        blocks.append(s.text.strip())
        if s.ref:
            refs.append(s.ref)
        if s.as_of:
            as_ofs.append(s.as_of)
    return "\n\n".join(blocks), "; ".join(refs), "; ".join(sorted(set(as_ofs)))


def research_claim(
    text: str,
    retriever: Optional[Retriever],
    *,
    root: Optional[Path] = None,
    limit: int = 3,
    as_of: Optional[str] = None,
) -> ClaimResult:
    """核验一条事实断言：先检索来源，再交给 source_grounding 判定。

    三态语义不变：
      - 检索器缺失 / 返回空 / 抛异常 → unverified（留白，不拦截）
      - 检索到来源但无原子被支撑 → unverified
      - 来源明确矛盾 → blocked
      - 来源支撑全部原子 → verified（带出处，仍提示「支撑≠为真」）
    """
    base = Path(root or Path.cwd())
    text = str(text or "").strip()
    if not text:
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter="retrieval",
            claim={"kind": "source_grounded", "text": ""},
            reason="research_claim requires non-empty 'text'",
        )
    if retriever is None:
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter="retrieval",
            claim={"kind": "source_grounded", "text": text},
            reason="no retriever supplied; unverified is not a rejection (inject a source first)",
        )

    try:
        raw = retriever(text, max(1, int(limit)))
    except Exception as exc:  # noqa: BLE001 — 检索失败只能留白，绝不拦截
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter="retrieval",
            claim={"kind": "source_grounded", "text": text},
            reason=f"retriever error: {type(exc).__name__}: {exc}",
            degraded=True,
        )

    sources = _coerce_sources(raw)
    if not sources:
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter="retrieval",
            claim={"kind": "source_grounded", "text": text},
            reason="retriever returned no usable sources; unverified is not a rejection",
            raw={"retrieved_count": 0},
        )

    source_text, joined_refs, joined_as_of = _merge_sources(sources)
    claim: Dict[str, Any] = {
        "kind": "source_grounded",
        "text": text,
        "source_text": source_text,
    }
    ref = joined_refs or None
    if ref:
        claim["source_ref"] = ref
    stamp = as_of or joined_as_of or None
    if stamp:
        claim["as_of"] = stamp

    result = verify_claim(claim, root=base)
    # 把检索元信息并进证据卡可见区域：adapter 标成 retrieval 链路，出处进 evidence
    result.adapter = "retrieval+source_grounding"
    result.raw["retrieved_count"] = len(sources)
    result.raw["sources"] = [s.to_dict() for s in sources]
    if joined_refs and joined_refs not in " ".join(result.evidence):
        result.evidence.append(f"retrieved from: {joined_refs}")
    return result
