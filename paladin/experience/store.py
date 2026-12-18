"""CapsuleStore — v1 经验库目录的双读单写适配层（stdlib only）。

- 读：目录里的每个 `*.json` 都当作一条记录，v1 老记录在内存里惰性升级
  （read-time upgrade），不主动改盘。
- 写：新增/更新一律写 Schema v2 JSON（`<capsule_id>.json`）。
- 旧 `ExperienceStore.add_experience()` 的行为不受影响；本类只是 MCP 工具层的存储后端。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .capsule import CapsuleStatus, EnvSignature, ExperienceCapsule, rank_for_recall
from .migration import is_v2_record, migrate_record_to_v2


class CapsuleStore:
    """目录型胶囊存储。每个胶囊一个 JSON 文件，兼容旧 v1 记录。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)

    # -- 内部 ------------------------------------------------------------- #
    def _iter_files(self) -> Iterable[Path]:
        for p in sorted(self.path.glob("*.json")):
            if p.name == "index.json" or p.name.endswith(".bak"):
                continue
            yield p

    def _capsule_file(self, capsule_id: str) -> Path:
        return self.path / f"{capsule_id}.json"

    # -- 读 --------------------------------------------------------------- #
    def all(self) -> List[ExperienceCapsule]:
        out: List[ExperienceCapsule] = []
        for p in self._iter_files():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            records = raw if isinstance(raw, list) else [raw]
            for rec in records:
                if isinstance(rec, dict):
                    try:
                        out.append(migrate_record_to_v2(rec))
                    except (TypeError, ValueError):
                        continue
        return out

    def get(self, capsule_id: str) -> Optional[ExperienceCapsule]:
        for c in self.all():
            if c.capsule_id == capsule_id:
                return c
        return None

    def find_by_signature(self, error_signature: str) -> List[ExperienceCapsule]:
        if not error_signature:
            return []
        return [c for c in self.all() if c.error_signature == error_signature]

    def recall(
        self,
        query: str = "",
        error_signature: str = "",
        env: Optional[EnvSignature] = None,
        min_reputation: float = 0.45,
        top_k: int = 3,
        include_quarantine: bool = False,
        now=None,
    ) -> List[tuple[float, ExperienceCapsule]]:
        """过滤（状态/环境/分数）+ 关键词相关性排序，返回 [(score, capsule)]。"""
        candidates = self.all()
        ranked = rank_for_recall(
            candidates, env=env, now=now, limit=len(candidates) + 1,
            include_quarantine=include_quarantine,
        )
        q = _tokens(query)
        out: List[tuple[float, ExperienceCapsule]] = []
        for weight, c in ranked:
            eff = c.reputation.effective_score(now, c.half_life_days)
            if eff < min_reputation and not include_quarantine:
                continue
            rel = 1.0
            if error_signature and c.error_signature == error_signature:
                rel = 1.0
            elif q:
                hay = _tokens(f"{c.trigger_pattern} {c.error_signature} {c.solution_summary}")
                if c.error_signature and error_signature and c.error_signature == error_signature:
                    rel = 1.0
                elif hay:
                    rel = len(q & hay) / max(len(q), 1)
                else:
                    rel = 0.0
                if rel <= 0:
                    continue
            out.append((round(weight * rel, 4), c))
        out.sort(key=lambda x: (-x[0], x[1].capsule_id))
        return out[: max(1, min(int(top_k), 10))]

    # -- 写 --------------------------------------------------------------- #
    def save(self, capsule: ExperienceCapsule) -> Path:
        target = self._capsule_file(capsule.capsule_id)
        target.write_text(capsule.to_json(), encoding="utf-8")
        return target


def _tokens(text: str) -> set[str]:
    import re

    words = re.findall(r"[a-zA-Z_]{2,}|[\u4e00-\u9fff]{2,}", (text or "").lower())
    return {w for w in words if len(w) >= 2}
