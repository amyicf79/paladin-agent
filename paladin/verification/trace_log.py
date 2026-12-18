"""核验轨迹落盘（append-only JSONL，零依赖）。

把「我验过了」从一句口头声明变成可回看的证据：
每次 verify_code / verify_imports.py 核验都追加一行，字段固定，
`fix_state` 通过回看同一 subject 的上一条记录自动判定是否「修正后重验」。

设计约束：
  * 三态 verdict 与 verify_claim 对齐：verified / unverified / blocked。
  * 写盘永不抛异常——轨迹是旁路可观测性，不能反过来弄挂核验本身。
  * 路径可由 PALADIN_VERIFY_TRACE 覆盖（测试隔离 / 自定义位置）。
  * 只追加，不重写；坏行读取时跳过，不让一条脏记录毁掉整个日志。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_TRACE = "~/.paladin/verify-trace.jsonl"
ENV_TRACE = "PALADIN_VERIFY_TRACE"

VERIFIED = "verified"
UNVERIFIED = "unverified"
BLOCKED = "blocked"
VALID_VERDICTS = (VERIFIED, UNVERIFIED, BLOCKED)

_FIX_TAIL = 500  # 判定 fix_state 时最多回看的行数


def trace_path(path: Optional[Path] = None) -> Path:
    """解析轨迹文件路径：显式 path > 环境变量 > 默认 ~/.paladin。"""
    if path is not None:
        return Path(path).expanduser()
    raw = os.environ.get(ENV_TRACE, "").strip()
    return Path(raw if raw else DEFAULT_TRACE).expanduser()


def _read_all(path: Path) -> List[Dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: List[Dict[str, Any]] = []
    for line in lines:
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _fix_state(rows: List[Dict[str, Any]], subject: str) -> str:
    """同一 subject 上一条非通过 → 本条算「修正后重验」。"""
    for row in reversed(rows[-_FIX_TAIL:]):
        if row.get("subject") == subject:
            return "after_fix" if row.get("verdict") in (BLOCKED, UNVERIFIED) else "first_pass"
    return "first_pass"


def record(
    verifier: str,
    subject: str,
    verdict: str,
    violations: int = 0,
    *,
    detail: str = "",
    path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """追加一条核验记录，返回写入的行（失败返回 None，永不抛异常）。"""
    target = trace_path(path)
    if verdict not in VALID_VERDICTS:
        verdict = UNVERIFIED
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        prior = _read_all(target)
        entry: Dict[str, Any] = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "verifier": str(verifier),
            "subject": str(subject),
            "verdict": verdict,
            "violations": max(0, int(violations)),
            "fix_state": _fix_state(prior, str(subject)),
        }
        if detail:
            entry["detail"] = str(detail)[:500]
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry
    except Exception:
        return None


def read_last(last: int = 20, *, path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """读取最近 N 条记录；坏行跳过，缺失文件返回空列表。"""
    rows = _read_all(trace_path(path))
    if last <= 0:
        return []
    return rows[-last:]


def read_stats(*, path: Optional[Path] = None) -> Dict[str, int]:
    """汇总计数，给回看命令的页脚用。"""
    rows = _read_all(trace_path(path))
    return {
        "total": len(rows),
        "verified": sum(1 for r in rows if r.get("verdict") == VERIFIED),
        "unverified": sum(1 for r in rows if r.get("verdict") == UNVERIFIED),
        "blocked": sum(1 for r in rows if r.get("verdict") == BLOCKED),
        "after_fix": sum(1 for r in rows if r.get("fix_state") == "after_fix"),
    }
