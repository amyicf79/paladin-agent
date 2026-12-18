"""事实断言的来源支撑核验（source grounding，零依赖）。

它回答的问题只有一个：**这条断言的可核对原子（数字 / 日期 / 单位）是否被给定来源支撑？**
它不回答「断言是否为真」——那是检索与人工的事。

三态（与 verify_claim 契约一致）：
  verified   —— 来源里找到断言的每个可核对原子（同上下文 + 同数值）
  blocked    —— 来源里找到同上下文、同单位但**不同数值**的明确反证
  unverified —— 没给来源 / 断言无可核对原子 / 来源不含该原子且无明确反证

铁律：缺来源 ≠ 断言为假。搜不到一律留白，绝不判 blocked。
`fact` kind 故意不注册到本适配器——必须显式用 `source_grounded` 并交出 `source_text`
才可能拿到 verified，让「交证据」成为调用方的硬约束。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional

from .claim import AdapterResult, ClaimStatus

_NUM = re.compile(
    r"(?P<prefix>[^\d]{0,12})(?P<num>\d+(?:\.\d+)?)"
    r"(?P<unit>%|％|年|月|日|元|万元|亿元|倍|岁|位|次)?"
)
_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    """NFKC 归一（全角数字/％→半角）+ 去空白，避免排版差异造成假阴性。"""
    return _WS.sub("", unicodedata.normalize("NFKC", text))


def _atoms(text: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for m in _NUM.finditer(_norm(text)):
        prefix = m.group("prefix")
        out.append({
            "prefix": prefix,
            "num": m.group("num"),
            "unit": m.group("unit") or "",
            "token": m.group("num") + (m.group("unit") or ""),
        })
    return out


_PUNCT = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def _prefix_compatible(a: str, b: str) -> bool:
    """来源上下文比断言长或短都算兼容（'该公司成立于' 与 '公司成立于'），
    但实词不同（'增长' vs '下降'）不兼容——避免数字相同就误判 verified。

    比较前剥离标点：多来源拼接的句间标点（',营收增长' vs '。营收增长'）
    不应把同一语义上下文判成不兼容；剥离后 '营收增长' 两边一致即兼容。
    """
    a = _PUNCT.sub("", a)
    b = _PUNCT.sub("", b)
    if not a or not b:
        return True  # 缺上下文时不靠它做判断
    return a.endswith(b) or b.endswith(a)


def grounding_adapter(
    claim: Dict[str, Any], root: Any, policy: Dict[str, Any]
) -> AdapterResult:
    """source_grounded：判断断言的可核对原子是否被 source_text 支撑。"""
    text = str(claim.get("text") or "").strip()
    source = claim.get("source_text")
    if not text:
        return AdapterResult(ClaimStatus.UNVERIFIED, reason="source_grounded requires non-empty 'text'")
    if not isinstance(source, str) or not source.strip():
        return AdapterResult(
            ClaimStatus.UNVERIFIED,
            reason="no source_text supplied; unverified is not a rejection (hand over evidence first)",
        )

    claim_atoms = _atoms(text)
    if not claim_atoms:
        return AdapterResult(
            ClaimStatus.UNVERIFIED,
            reason="claim has no checkable atoms (number/date/unit); static grounding cannot decide",
        )
    # 来源没有可核对原子时也走下面的循环：每个 claim 原子都会进 unsupported，
    # 于是「未核实」能明确说出哪个数字没被支撑——这正是证据该给的信息。
    source_atoms = _atoms(source)

    matched: List[str] = []
    contradictions: List[str] = []
    unsupported: List[str] = []

    for atom in claim_atoms:
        same_value = [
            s for s in source_atoms
            if s["num"] == atom["num"] and s["unit"] == atom["unit"]
            and _prefix_compatible(atom["prefix"], s["prefix"])
        ]
        if same_value:
            matched.append(f"source contains {atom['token']!r} in matching context {atom['prefix']!r}")
            continue
        # 同值兜底：来源任意位置已有该数值（同单位），只是上下文写法不同
        # （如断言「肌酐检查值为 104」vs 表格「肌酐(CREA) | 104」）——数值确实出现，
        # 就绝不是「来源明确反驳」。缺证据上下文只能判 unverified，不能 blocks。
        same_value_anywhere = [
            s for s in source_atoms
            if s["num"] == atom["num"] and s["unit"] == atom["unit"]
        ]
        if same_value_anywhere:
            unsupported.append(
                f"{atom['token']!r} present in source but context differs "
                f"(claim {atom['prefix']!r}); not a contradiction"
            )
            continue
        # 明确反证必须「上下文兼容 + 同单位 + 数值不同」且来源无该数值。
        counter = [
            s for s in source_atoms
            if s["num"] != atom["num"] and s["unit"] == atom["unit"]
            and _prefix_compatible(atom["prefix"], s["prefix"])
        ]
        if counter:
            got = ", ".join(sorted({s["token"] for s in counter}))
            contradictions.append(
                f"claim says {atom['token']!r} but source says {got} in context {atom['prefix']!r}"
            )
        else:
            unsupported.append(f"{atom['token']!r} not found in source context {atom['prefix']!r}")

    ref: Optional[str] = claim.get("source_ref")
    as_of: Optional[str] = claim.get("as_of")
    prov: List[str] = []
    if ref:
        prov.append(f"source_ref={ref}")
    if as_of:
        prov.append(f"as_of={as_of}")

    if contradictions:
        return AdapterResult(
            ClaimStatus.BLOCKED,
            evidence=contradictions + prov,
            reason="source explicitly contradicts the claim",
            raw={"claim_atoms": claim_atoms, "source_atoms": source_atoms},
        )
    if unsupported:
        return AdapterResult(
            ClaimStatus.UNVERIFIED,
            evidence=matched + unsupported + prov,
            reason="source does not contain some claim atoms; no explicit counter-evidence",
            raw={"claim_atoms": claim_atoms, "source_atoms": source_atoms},
        )
    return AdapterResult(
        ClaimStatus.VERIFIED,
        evidence=matched + prov,
        reason="all checkable atoms found in source (grounded; not a truth judgement)",
        raw={"claim_atoms": claim_atoms, "source_atoms": source_atoms},
    )
