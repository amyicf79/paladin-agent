"""budget_bridge.py — 把 MCP `check_budget` 接到真实的元认知门控与熵预算模块。

设计原则（stdlib only，零第三方依赖）：
  * **只读信号，不夺决策权**：`MetacognitionGate.assess()` 给出任务级置信度门控，
    `EntropyBudget.compute_entropy()` 给出经验库级健康度；两者都作为 `check_budget`
    的信号输入，确定性预算/循环规则仍是第一优先级。
  * **异常一律兜底**：任一核心模块抛错/缺数据时返回 `{"available": False, "error": ...}`，
    绝不阻断门禁调用（调用方自动退回纯启发式）。
  * **短 TTL 缓存**：门控按 (store, task_signature, risk_level) 缓存 15s，
    库健康度按 store 缓存 30s，且目录 mtime 变化时立即失效。
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional, Tuple

GATE_TTL_SEC = 15.0
ENTROPY_TTL_SEC = 30.0

# key -> (computed_at, dir_mtime, payload)
_gate_cache: Dict[Tuple[str, str, str], Tuple[float, float, Dict[str, Any]]] = {}
_entropy_cache: Dict[str, Tuple[float, float, Dict[str, Any]]] = {}


def clear_signal_caches() -> None:
    """测试或显式刷新时清空信号缓存。"""
    _gate_cache.clear()
    _entropy_cache.clear()


def _dir_mtime(store_path: str) -> float:
    try:
        return os.stat(store_path).st_mtime
    except OSError:
        return -1.0


def metacognition_signal(
    store_path: str,
    task_signature: str,
    risk_level: str = "normal",
    *,
    use_cache: bool = True,
    ttl_sec: float = GATE_TTL_SEC,
) -> Dict[str, Any]:
    """调用真实 `MetacognitionGate.assess()` 获取任务级门控信号。"""
    store_abs = os.path.abspath(store_path)
    mtime = _dir_mtime(store_abs)
    key = (store_abs, task_signature, risk_level)
    now = time.time()
    if use_cache:
        hit = _gate_cache.get(key)
        if hit and now - hit[0] < ttl_sec and hit[1] == mtime:
            payload = dict(hit[2])
            payload["cached"] = True
            return payload

    try:
        from paladin.gating.metacognition_gate import MetacognitionGate

        gate = MetacognitionGate(audit_enabled=False, store_path=store_abs)
        decision = gate.assess(task_signature, risk_level=risk_level)
        payload: Dict[str, Any] = {
            "available": True,
            "allow": bool(decision.allow),
            "confidence": round(float(decision.confidence), 3),
            "zone": decision.zone,
            "recommended_path": decision.recommended_path,
            "reason": decision.reason,
            "cached": False,
        }
    except Exception as exc:  # noqa: BLE001 - 兜底：门禁核心不得因附加信号失败
        payload = {
            "available": False,
            "error": f"{type(exc).__name__}: {exc}",
            "cached": False,
        }

    if use_cache and payload.get("available"):
        _gate_cache[key] = (now, mtime, dict(payload))
    return payload


def store_health_signal(
    store_path: str,
    *,
    use_cache: bool = True,
    ttl_sec: float = ENTROPY_TTL_SEC,
) -> Dict[str, Any]:
    """调用真实 `EntropyBudget.compute_entropy()` 获取经验库级健康度。"""
    store_abs = os.path.abspath(store_path)
    mtime = _dir_mtime(store_abs)
    now = time.time()
    if use_cache:
        hit = _entropy_cache.get(store_abs)
        if hit and now - hit[0] < ttl_sec and hit[1] == mtime:
            payload = dict(hit[2])
            payload["cached"] = True
            return payload

    try:
        from paladin.gating.entropy_budget import EntropyBudget

        report = EntropyBudget(store_abs).compute_entropy()
        payload = {
            "available": True,
            "total_experiences": int(report.total_experiences),
            "entropy_score": round(float(report.entropy_score), 4),
            "diversity_score": round(float(report.diversity_score), 4),
            "redundancy_score": round(float(report.redundancy_score), 4),
            "coverage_score": round(float(report.coverage_score), 4),
            "decay_count": int(report.decay_count),
            "expansion_suggestions": list(report.expansion_suggestions)[:3],
            "cached": False,
        }
    except Exception as exc:  # noqa: BLE001 - 兜底
        payload = {
            "available": False,
            "error": f"{type(exc).__name__}: {exc}",
            "cached": False,
        }

    if use_cache and payload.get("available"):
        _entropy_cache[store_abs] = (now, mtime, dict(payload))
    return payload
