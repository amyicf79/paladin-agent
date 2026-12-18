"""通用存在性核验：verify_claim 统一入口 + 可插拔适配器。

三态输出（与 verify_code 的 passed/violations 正交，不替代门禁）：
  verified   —— 有证据确认断言成立
  unverified —— 无证据 / 无对应适配器 / 动态或事实类，无法判定（留白，不拦截）
  blocked    —— 有证据确认断言不成立（明确证伪）

设计原则：宁可 unverified，不可把「查不到」误当「不存在」。
"""
from .claim import ClaimStatus, ClaimResult, verify_claim
from . import trace_log
from . import evidence_card
from .retrieval import RetrievedSource, research_claim
from .local_sources import LocalFileSource

# 导入 adapters 触发内置适配器注册（副作用即契约，见 docs/VERIFY_CLAIM_CONTRACT.md）
from . import adapters as _adapters  # noqa: F401

__all__ = [
    "ClaimStatus",
    "ClaimResult",
    "verify_claim",
    "trace_log",
    "evidence_card",
    "RetrievedSource",
    "research_claim",
    "LocalFileSource",
]
