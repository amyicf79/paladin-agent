"""verify_claim — 通用存在性核验统一入口。

把「这个断言有没有证据」从「代码能不能跑」里拆出来，供任意 Agent / Skill 调用：

    verify_claim({"kind": "python_import", "module": "paladin.gating.entropy_budget"},
                 source="auto", root=Path("."))

三态语义（不可混淆）：
  verified   —— 适配器找到明确证据，断言成立
  blocked    —— 适配器找到明确反证，断言不成立（唯一可拦截态）
  unverified —— 没有对应适配器 / 动态或事实类 / 适配器异常：留白，不拦截

铁律：**缺证据 ≠ 断言为假**。任何例外、异常、识别不了的输入都降级为 unverified，
统一入口不抛异常（advisory 门禁，fail-open 但不沉默：reason 必须给出）。

适配器契约见 docs/VERIFY_CLAIM_CONTRACT.md。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


class ClaimStatus(str, Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    BLOCKED = "blocked"


@dataclass
class AdapterResult:
    """适配器返回值；status 必须落在 ClaimStatus 三态内。"""
    status: ClaimStatus
    evidence: List[str] = field(default_factory=list)
    reason: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ClaimResult:
    status: ClaimStatus
    adapter: str
    claim: Dict[str, Any]
    evidence: List[str] = field(default_factory=list)
    reason: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)
    degraded: bool = False

    @property
    def passed(self) -> bool:
        """没有明确反证即通过；unverified 不阻断，只提示。"""
        return self.status is not ClaimStatus.BLOCKED

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "adapter": self.adapter,
            "claim": dict(self.claim),
            "evidence": list(self.evidence),
            "reason": self.reason,
            "raw": dict(self.raw),
            "degraded": self.degraded,
            "passed": self.passed,
        }


AdapterFn = Callable[[Dict[str, Any], Path, Dict[str, Any]], AdapterResult]

_ADAPTERS: Dict[str, AdapterFn] = {}
_KIND_TO_ADAPTER: Dict[str, str] = {
    "python_import": "python_ast",
    "python_code": "python_ast",
    "cli_subcommand": "repo_grep",
    "path_exists": "repo_grep",
    "symbol_exists": "repo_grep",
}


def register_adapter(name: str, fn: AdapterFn, kinds: Optional[List[str]] = None) -> None:
    """注册适配器；同名覆盖便于测试替身，kinds 决定 auto 分派。"""
    _ADAPTERS[name] = fn
    for kind in kinds or []:
        _KIND_TO_ADAPTER[kind] = name


def available_adapters() -> List[str]:
    return sorted(_ADAPTERS)


def _normalize_claim(claim: Any) -> Dict[str, Any]:
    if isinstance(claim, dict):
        return dict(claim)
    if isinstance(claim, str):
        return {"kind": "text", "text": claim}
    return {"kind": "invalid", "value": repr(claim)}


def verify_claim(
    claim: Any,
    *,
    source: Optional[str] = None,
    root: Optional[Path] = None,
    policy: Optional[Dict[str, Any]] = None,
) -> ClaimResult:
    """核验一条断言。永远返回结果，不抛异常。"""
    normalized = _normalize_claim(claim)
    base = Path(root or Path.cwd())
    try:
        base = base.resolve()
    except OSError:
        pass
    opts = dict(policy or {})
    kind = str(normalized.get("kind") or "")
    # "auto" 是“按 kind 自动分派”的哨兵（契约/文档/CLI 都用这个值），
    # 不是适配器名。若不特殊处理，会被当成注册表名去查、永远找不到而留白——
    # 照文档示例调用反而让门禁失效。None 与 "auto" 语义一致。
    adapter_name = _KIND_TO_ADAPTER.get(kind) if (source is None or source == "auto") else source

    if not adapter_name:
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter="none",
            claim=normalized,
            reason=f"no adapter for claim kind {kind!r}; unverified is not a rejection",
        )
    adapter_fn = _ADAPTERS.get(adapter_name)
    if adapter_fn is None:
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter=adapter_name,
            claim=normalized,
            reason=f"adapter {adapter_name!r} is not registered",
        )

    try:
        result = adapter_fn(normalized, base, opts)
        status = result.status
        if not isinstance(status, ClaimStatus):
            status = ClaimStatus(str(getattr(status, "value", status)))
    except Exception as exc:  # noqa: BLE001 — advisory 门禁：异常只能留白，不能拦截
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter=adapter_name,
            claim=normalized,
            reason=f"adapter {adapter_name!r} error: {type(exc).__name__}: {exc}",
            degraded=True,
        )

    if status not in ClaimStatus:
        return ClaimResult(
            status=ClaimStatus.UNVERIFIED,
            adapter=adapter_name,
            claim=normalized,
            reason=f"adapter returned unknown status {status!r}",
            degraded=True,
        )
    if status is ClaimStatus.BLOCKED and not result.evidence:
        # 没有反证就不能拦截：降级留白，保持「明确证伪才 blocked」的契约
        status = ClaimStatus.UNVERIFIED
        result.reason = (result.reason + "; blocked without evidence downgraded").strip("; ")
    return ClaimResult(
        status=status,
        adapter=adapter_name,
        claim=normalized,
        evidence=list(result.evidence),
        reason=result.reason,
        raw=dict(result.raw),
    )
