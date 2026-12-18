"""budget_ledger.py — check_budget 的真实扣费账本（stdlib only）。

设计原则：
  * 只记账、不夺决策权：账本记录每个 task 的累计「预估消耗」与「实际消耗」，
    以及最近一次权威预算快照，供 check_budget 续算剩余预算；决策仍由
    check_budget 的确定性规则 + 门控信号给出。
  * 持久化兜底（fail-open）：写盘失败绝不影响门禁决策，内存态仍可用；
    读盘失败返回空账本，预算不因账本异常而阻断。
  * 跨进程续读：进程重启后从磁盘恢复账本，预算不因重启归零。

账本落盘位置：`<store_path>.parent/.paladin-budget-ledger.json`
（放在胶囊库目录之外，避免写账本改动库目录 mtime，误伤 budget_bridge 的
目录 mtime 信号缓存；也避免被 CapsuleStore 的 `*.json` 扫描当成胶囊）。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

LEDGER_FILENAME = ".paladin-budget-ledger.json"
MAX_HISTORY = 200


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class BudgetLedger:
    """按 task_id 累计 token 消耗的轻量账本。"""

    def __init__(self, store_path: str | Path, *, ledger_path: Optional[str | Path] = None):
        self.store_path = Path(store_path)
        if ledger_path is not None:
            self.path = Path(ledger_path)
        else:
            self.path = self.store_path.parent / LEDGER_FILENAME
        self._data: Dict[str, Any] = {"version": 1, "tasks": {}}
        self._loaded = False
        self._load()

    # -- 磁盘 ------------------------------------------------------------- #
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return
        if not isinstance(raw, dict) or not isinstance(raw.get("tasks"), dict):
            return
        self._data = {"version": 1, "tasks": raw["tasks"]}
        self._loaded = True

    def _persist(self) -> bool:
        """写盘；失败返回 False（调用方据此标注 persisted）。"""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, self.path)
            self._loaded = True
            return True
        except OSError:
            return False

    # -- 查询 ------------------------------------------------------------- #
    @staticmethod
    def _projected_remaining(t: Dict[str, Any]) -> Optional[int]:
        """推算当前剩余 = 快照剩余 - 自快照以来的累计估算消耗。"""
        r = t.get("remaining")
        if not isinstance(r, int) or r < 0:
            return None
        basis = t.get("remaining_basis_total")
        if not isinstance(basis, int):
            basis = 0
        spent_since = int(t.get("total_estimated", 0)) - basis
        return max(0, r - spent_since)

    def remaining(self, task_id: str) -> Optional[int]:
        """推算当前剩余预算；无快照则 None（调用方不传时靠它续读）。"""
        t = self._data["tasks"].get(task_id)
        if not isinstance(t, dict):
            return None
        return self._projected_remaining(t)

    def snapshot(self, task_id: str) -> Optional[Dict[str, Any]]:
        t = self._data["tasks"].get(task_id)
        if not isinstance(t, dict):
            return None
        return dict(t)

    # -- 记账 ------------------------------------------------------------- #
    def record(
        self,
        task_id: str,
        *,
        action: str,
        estimated_tokens: int = 0,
        remaining: Optional[int] = None,
        actual_tokens: int = 0,
        decision: str = "allow",
    ) -> Dict[str, Any]:
        """记一笔扣费，返回该 task 的最新账本快照。"""
        t = self._data["tasks"].setdefault(
            task_id,
            {"total_estimated": 0, "total_actual": 0, "remaining": None, "history": []},
        )
        before = int(t.get("total_estimated", 0))
        t["total_estimated"] = before + int(estimated_tokens)
        t["total_actual"] = int(t.get("total_actual", 0)) + int(actual_tokens)
        if remaining is not None:
            t["remaining"] = int(remaining)
            # 快照对应的累计（本次动作前），用于推算自快照以来的消耗
            t["remaining_basis_total"] = before
        hist = t.setdefault("history", [])
        hist.append(
            {
                "at": _now_iso(),
                "action": action,
                "estimated_tokens": int(estimated_tokens),
                "actual_tokens": int(actual_tokens),
                "remaining": remaining,
                "decision": decision,
            }
        )
        del hist[:-MAX_HISTORY]
        t["last_updated"] = _now_iso()

        persisted = self._persist()
        return {
            "task_id": task_id,
            "spent_estimated": t["total_estimated"],
            "spent_actual": t["total_actual"],
            "remaining_budget": self._projected_remaining(t),  # 本次动作后的推算剩余
            "history_count": len(hist),
            "persisted": persisted,
        }
