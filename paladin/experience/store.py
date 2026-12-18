"""CapsuleStore — v1 经验库目录的双读单写适配层（stdlib only）。

- 读：目录里的每个 `*.json` 都当作一条记录，v1 老记录在内存里惰性升级
  （read-time upgrade），不主动改盘。
- 写：新增/更新一律写 Schema v2 JSON（`<capsule_id>.json`）。
- 旧 `ExperienceStore.add_experience()` 已切到默认单写 Schema v2（QUARANTINE），
  可用 `PALADIN_WRITE_SCHEMA=v1` 或构造参数 `write_v2=False` 秒级回退旧格式。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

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


# --------------------------------------------------------------------------- #
# 统一读取投影：v2 Capsule -> semantic_search / experience_graph 期望的 v1 字段形状
# 只读，不修改磁盘上的存量文件。
# --------------------------------------------------------------------------- #
def _status_allowed(
    status: CapsuleStatus,
    *,
    include_quarantine: bool,
    include_poisoned: bool,
    include_deprecated: bool,
) -> bool:
    if status is CapsuleStatus.ACTIVE:
        return True
    if status is CapsuleStatus.QUARANTINE:
        return include_quarantine
    if status is CapsuleStatus.POISONED:
        return include_poisoned
    if status is CapsuleStatus.DEPRECATED:
        return include_deprecated
    return False


def project_capsule_for_search(capsule: ExperienceCapsule) -> Dict[str, Any]:
    """把 Schema v2 胶囊映射为 `semantic_search` / `experience_graph` 读取的字段。"""
    extra = capsule.extra or {}
    legacy = extra.get("legacy_fields")
    if not isinstance(legacy, dict):
        legacy = {}
    tool_name = (
        extra.get("v1_tool_name") or extra.get("tool_name") or legacy.get("tool_name", "")
    )
    if not tool_name:
        # MCP 写入的 v2 胶囊没有 tool_name 字段：退回 trigger_pattern 作为可读标签，
        # 避免投影后 tool_name 为空导致检索展示 / 库健康度统计退化成同一个 "" 工具。
        tool_name = (capsule.trigger_pattern or "")[:60]
    error_type = (
        extra.get("error_type") or extra.get("v1_error_type") or legacy.get("error_type", "")
    )
    error_message = (
        extra.get("v1_error_message")
        or legacy.get("error_message")
        or capsule.error_signature
        or ""
    )
    original_code = (
        extra.get("v1_original_code") or extra.get("original_code") or legacy.get("original_code", "")
    )
    repaired_code = (
        capsule.patch_or_snippet or legacy.get("repaired_code", "") or legacy.get("code", "")
    )
    return {
        "capsule_id": capsule.capsule_id,
        "capsule_status": capsule.status.value,
        "tool_name": tool_name,
        "problem_signature": capsule.trigger_pattern,
        "error_type": error_type,
        "error_message": error_message,
        "error_signature": capsule.error_signature,
        "original_code": original_code,
        "repaired_code": repaired_code,
        # v1 的 action 字段承担“修复动作/解法文本”，映射为 v2 的 solution_summary
        "action": capsule.solution_summary,
        "solution_steps": " ".join(capsule.solution_steps),
        "success": bool(capsule.evidence and capsule.evidence.passed),
        "timestamp": capsule.created_at,
        "source_agent": capsule.source_agent,
        "reputation_score": capsule.reputation.score,
    }


def project_record_for_search(
    raw: Dict[str, Any],
    *,
    include_quarantine: bool = False,
    include_poisoned: bool = False,
    include_deprecated: bool = False,
) -> Optional[Dict[str, Any]]:
    """单条记录投影：v1 原样保留；v2 按状态过滤后再投影。"""
    if not isinstance(raw, dict):
        return None
    if not is_v2_record(raw):
        # v1 无状态字段，保持重组前的索引行为，不受 v2 状态过滤影响
        return dict(raw)
    try:
        capsule = migrate_record_to_v2(raw)
    except (TypeError, ValueError):
        return None
    if not _status_allowed(
        capsule.status,
        include_quarantine=include_quarantine,
        include_poisoned=include_poisoned,
        include_deprecated=include_deprecated,
    ):
        return None
    return project_capsule_for_search(capsule)


def iter_projected_records(
    store_dir: str | Path,
    *,
    include_quarantine: bool = False,
    include_poisoned: bool = False,
    include_deprecated: bool = False,
) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """遍历经验库目录，产出 `(filename, projected_record)`。

    - 单记录文件的 filename 为磁盘文件名；多记录 list 文件用 `<name>#<index>` 去重。
    - v1 文件原样产出；v2 默认只产出 ACTIVE，quarantine/poisoned/deprecated 通过开关放行。
    """
    root = Path(store_dir)
    if not root.is_dir():
        return
    for path in sorted(root.glob("*.json")):
        if path.name == "index.json":
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        records = raw if isinstance(raw, list) else [raw]
        multi = len(records) > 1
        for idx, rec in enumerate(records):
            projected = project_record_for_search(
                rec,
                include_quarantine=include_quarantine,
                include_poisoned=include_poisoned,
                include_deprecated=include_deprecated,
            )
            if projected is None:
                continue
            filename = f"{path.name}#{idx}" if multi else path.name
            yield filename, projected


def read_projected_record(
    store_dir: str | Path,
    filename: str,
    *,
    include_quarantine: bool = False,
    include_poisoned: bool = False,
    include_deprecated: bool = False,
) -> Optional[Dict[str, Any]]:
    """按 filename 再读一次并投影（供 ExperienceStore.find_similar 等封装层使用）。"""
    base_name, sep, idx_text = str(filename).partition("#")
    path = Path(store_dir) / base_name
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if isinstance(raw, list):
        if sep:
            try:
                raw = raw[int(idx_text)]
            except (ValueError, IndexError):
                return None
        elif len(raw) == 1:
            raw = raw[0]
        else:
            return None
    return project_record_for_search(
        raw,
        include_quarantine=include_quarantine,
        include_poisoned=include_poisoned,
        include_deprecated=include_deprecated,
    )
