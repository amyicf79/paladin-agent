"""v1 Experience -> v2 ExperienceCapsule 迁移层（stdlib only）。

兼容适配器 `is_v2_record` / `migrate_record_to_v2` 已收进 `paladin/experience/capsule.py`
（单文件可独立 import）；这里统一从 `.capsule` 重导出，并保留依赖目录的批量离线迁移
`migrate_record_files`。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .capsule import (  # noqa: F401  (re-export)
    SCHEMA_VERSION as SCHEMA_V2,
    is_v2_record,
    migrate_record_to_v2,
)


# --------------------------------------------------------------------------- #
# 离线批量迁移（带 .bak 备份 + dry-run）
# --------------------------------------------------------------------------- #
def migrate_record_files(
    store_dir: str | Path,
    apply: bool = False,
    backup_suffix: str = ".v1.bak",
) -> Tuple[int, int, List[str]]:
    """扫描目录下所有 *.json 经验记录，v1 原地升级为 v2。

    返回 (v1_count, v2_count, written_files)。apply=False 只统计不动盘。
    真正写入前为每个文件生成 `<name><backup_suffix>` 备份。
    """
    store_dir = Path(store_dir)
    v1 = v2 = 0
    written: List[str] = []
    if not store_dir.is_dir():
        return 0, 0, []

    for path in sorted(store_dir.glob("*.json")):
        if path.name == "index.json" or path.name.endswith(backup_suffix):
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        records = raw if isinstance(raw, list) else [raw]
        migrated: List[Dict[str, Any]] = []
        changed = False
        for rec in records:
            if not isinstance(rec, dict):
                continue
            if is_v2_record(rec):
                v2 += 1
                migrated.append(rec)
            else:
                v1 += 1
                changed = True
                migrated.append(migrate_record_to_v2(rec).to_dict())
        if apply and changed:
            backup = path.with_name(path.name + backup_suffix)
            if not backup.exists():
                shutil.copy2(path, backup)
            payload: Any = migrated if isinstance(raw, list) else migrated[0]
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            written.append(path.name)
    return v1, v2, written
