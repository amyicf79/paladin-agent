"""Paladin v2.0 — Experience Capsule Schema v2 (stdlib only).

修正自「Experience Capsule Schema v2」草案，解决 6 个实现层缺陷：

  1. 隔离期失效：带 evidence 的新胶囊一刀切跳过 QUARANTINE → 现在必须经
     「跨 Agent 独立复现」(reproduction_count>=1 且 reproduced_by 含非 source_agent)
     才能转 ACTIVE，且声誉分需 >= ACTIVE_THRESHOLD。
  2. 状态流转脱节：record() 不触发重算，连败 3 次仍显示 ACTIVE → 现在
     record_outcome() / evaluate_status() 统一由 _recompute() 驱动。
  3. DEPRECATED 不可达：原 evaluate_status 无任何分支产生该状态 → 现在由 TTL
     (last_verified_at + ttl_days) 或 superseded_by 产生。
  4. half_life_days / last_decay_at / ttl_days 是死字段 → 现在 effective_score()
     真正按半衰期衰减（只衰减高于中性分 0.5 的信任，低于 0.5 不自动回血），
     evaluate_status() 记账 last_decay_at。
  5. 缺 from_dict / 缺版本演进 / 缺 ID 生成 → 补 from_dict()、new_version()、
     make_capsule_id()、normalize_error_signature()、v1 Experience 迁移。
  6. 指纹忽略 runtime_mode → fingerprint() 纳入 runtime_mode。

设计约束：零第三方依赖（仅标准库），可独立 import（不依赖 paladin 包），
落地时直接放到 paladin/experience/capsule.py。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = "2.0"
NEUTRAL_SCORE = 0.5
ACTIVE_THRESHOLD = 0.45
POISON_THRESHOLD = 0.25
MAX_CONSECUTIVE_FAILURES = 2
DEFAULT_HALF_LIFE_DAYS = 30
SUCCESS_GAIN = 0.12
FAILURE_LOSS_RATIO = 0.22
FAILURE_LOSS_FIXED = 0.05


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def _now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return _now(dt).isoformat()


def _parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _now(dt)


# --------------------------------------------------------------------------- #
# 错误签名归一化（去掉路径/数字/十六进制/行号，稳定哈希）
# --------------------------------------------------------------------------- #
_RE_PATH = re.compile(r"(?:[A-Za-z]:)?(?:[/\\][\w.\-]+)+")
_RE_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-f]{8,}\b")
_RE_NUM = re.compile(r"\b\d+(?:\.\d+)?\b")
_RE_WS = re.compile(r"\s+")


def normalize_error_signature(error_type: str, error_message: str = "") -> str:
    """把 (异常类型, 消息) 归一化成稳定签名，供跨会话/跨 Agent 检索。

    同一错误在不同机器路径、不同内存地址、不同行号下应当得到相同签名。
    """
    msg = error_message or ""
    msg = _RE_PATH.sub("<path>", msg)
    msg = _RE_HEX.sub("<hex>", msg)
    msg = _RE_NUM.sub("<n>", msg)
    msg = _RE_WS.sub(" ", msg).strip().lower()
    msg = msg[:160]
    digest = hashlib.sha256(f"{error_type.strip().lower()}::{msg}".encode("utf-8")).hexdigest()[:10]
    return f"err_{digest}"


def make_capsule_id(trigger_pattern: str, error_signature: str, env_fp: str = "") -> str:
    raw = f"{trigger_pattern.strip().lower()}::{error_signature}::{env_fp}"
    return "cap_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------------------------------- #
# 枚举
# --------------------------------------------------------------------------- #
class CapsuleStatus(str, Enum):
    QUARANTINE = "quarantine"   # 隔离区：待跨 Agent 复现，不参与常规召回
    ACTIVE = "active"           # 活跃：可被 MCP recall 召回
    DEPRECATED = "deprecated"   # 已弃用：TTL 过期或被新版本取代，仅留审计
    POISONED = "poisoned"       # 毒经验：安全一票否决/连败，永久禁召回


# --------------------------------------------------------------------------- #
# 环境指纹
# --------------------------------------------------------------------------- #
@dataclass
class EnvSignature:
    """环境指纹：防「Mac 上有效、Linux 上炸掉」的假经验被硬套。"""
    os_name: str = "any"                       # "linux" | "darwin" | "windows" | "any"
    python_version: str = "3.10"               # 取 major.minor，如 "3.12"
    runtime_mode: str = "stdlib"               # "stdlib" | "venv" | "docker" | "sandbox"
    dependencies: Dict[str, str] = field(default_factory=dict)
    tags: List[str] = field(default_factory=list)

    def canonical(self) -> Dict[str, Any]:
        return {
            "os": self.os_name.lower(),
            "py": self.python_version,
            "runtime": self.runtime_mode.lower(),
            "deps": sorted((k.lower(), str(v)) for k, v in self.dependencies.items()),
        }

    def fingerprint(self) -> str:
        raw = json.dumps(self.canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]

    def compat(self, other: "EnvSignature") -> str:
        """返回兼容档位：exact / compatible / degraded / incompatible。"""
        if self.fingerprint() == other.fingerprint():
            return "exact"
        # 任一端口径为 any 视为弱约束，可兼容
        if self.os_name == "any" or other.os_name == "any":
            return "compatible"
        if self.os_name.lower() != other.os_name.lower():
            return "incompatible"
        if self.python_version != other.python_version:
            major = lambda v: v.split(".")[0]
            return "compatible" if major(self.python_version) == major(other.python_version) else "incompatible"
        if self.runtime_mode.lower() != other.runtime_mode.lower():
            return "degraded"
        return "compatible"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "EnvSignature":
        data = data or {}
        return cls(
            os_name=data.get("os_name", "any"),
            python_version=data.get("python_version", "3.10"),
            runtime_mode=data.get("runtime_mode", "stdlib"),
            dependencies=dict(data.get("dependencies") or {}),
            tags=list(data.get("tags") or []),
        )


# --------------------------------------------------------------------------- #
# 验证证据
# --------------------------------------------------------------------------- #
@dataclass
class VerificationEvidence:
    passed: bool = False
    validator_version: str = ""
    command_or_check: str = ""
    stdout_summary: str = ""
    exec_ms: int = 0
    token_saved_estimate: int = 0
    verified_at: str = field(default_factory=lambda: _iso(datetime.now(timezone.utc)))
    sandbox_policy_passed: bool = False
    reproduction_count: int = 0                 # 独立复现成功次数（跨会话/跨 Agent）
    reproduced_by: List[str] = field(default_factory=list)

    def is_valid(self) -> bool:
        return bool(
            self.passed
            and self.sandbox_policy_passed
            and self.validator_version
            and self.command_or_check
        )

    def reproduced_by_other_than(self, source_agent: str) -> bool:
        return any(a != source_agent for a in self.reproduced_by)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> Optional["VerificationEvidence"]:
        if not data:
            return None
        return cls(
            passed=bool(data.get("passed", False)),
            validator_version=data.get("validator_version", ""),
            command_or_check=data.get("command_or_check", ""),
            stdout_summary=data.get("stdout_summary", ""),
            exec_ms=int(data.get("exec_ms", 0)),
            token_saved_estimate=int(data.get("token_saved_estimate", 0)),
            verified_at=data.get("verified_at", ""),
            sandbox_policy_passed=bool(data.get("sandbox_policy_passed", False)),
            reproduction_count=int(data.get("reproduction_count", 0)),
            reproduced_by=list(data.get("reproduced_by") or []),
        )


# --------------------------------------------------------------------------- #
# 声誉状态（非对称计分 + 半衰期衰减 + 防毒）
# --------------------------------------------------------------------------- #
@dataclass
class ReputationState:
    score: float = NEUTRAL_SCORE
    success_count: int = 0
    failure_count: int = 0
    consecutive_failures: int = 0
    reported_unsafe: int = 0
    score_updated_at: str = field(default_factory=lambda: _iso(datetime.now(timezone.utc)))
    last_used_at: Optional[str] = None
    last_decay_at: Optional[str] = None

    # -- 计分 ------------------------------------------------------------- #
    def record(self, outcome: str, now: Optional[datetime] = None) -> None:
        """outcome in {"success", "failure", "unsafe"}。只改分，不改 status。"""
        now_dt = _now(now)
        self.last_used_at = _iso(now_dt)
        self._materialize_decay(now_dt)

        if outcome == "unsafe":
            self.reported_unsafe += 1
            self.score = 0.0
            self.consecutive_failures += 1
        elif outcome == "success":
            self.success_count += 1
            self.consecutive_failures = 0
            self.score = round(min(1.0, self.score + SUCCESS_GAIN * (1.0 - self.score)), 4)
        elif outcome == "failure":
            self.failure_count += 1
            self.consecutive_failures += 1
            self.score = round(max(0.0, self.score - FAILURE_LOSS_RATIO * self.score - FAILURE_LOSS_FIXED), 4)
        else:
            raise ValueError(f"unknown outcome: {outcome!r}")
        self.score_updated_at = _iso(now_dt)

    # -- 衰减 ------------------------------------------------------------- #
    def effective_score(
        self, now: Optional[datetime] = None, half_life_days: float = DEFAULT_HALF_LIFE_DAYS
    ) -> float:
        """按半衰期把「高于中性分」的信任往 0.5 衰减；低于 0.5 不自动回血。"""
        if half_life_days <= 0 or self.score <= NEUTRAL_SCORE:
            return self.score
        last = _parse_iso(self.score_updated_at) or _now(now)
        days = max(0.0, (_now(now) - last).total_seconds() / 86400.0)
        if days <= 0:
            return self.score
        factor = 0.5 ** (days / half_life_days)
        return round(NEUTRAL_SCORE + (self.score - NEUTRAL_SCORE) * factor, 4)

    def _materialize_decay(self, now: datetime, half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> None:
        eff = self.effective_score(now, half_life_days)
        if eff != self.score:
            self.score = eff
            self.score_updated_at = _iso(now)
        self.last_decay_at = _iso(now)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ReputationState":
        data = data or {}
        return cls(
            score=float(data.get("score", NEUTRAL_SCORE)),
            success_count=int(data.get("success_count", 0)),
            failure_count=int(data.get("failure_count", 0)),
            consecutive_failures=int(data.get("consecutive_failures", 0)),
            reported_unsafe=int(data.get("reported_unsafe", 0)),
            score_updated_at=data.get("score_updated_at") or _iso(datetime.now(timezone.utc)),
            last_used_at=data.get("last_used_at"),
            last_decay_at=data.get("last_decay_at"),
        )


# --------------------------------------------------------------------------- #
# 经验胶囊
# --------------------------------------------------------------------------- #
@dataclass
class ExperienceCapsule:
    schema_version: str = SCHEMA_VERSION
    capsule_id: str = ""
    parent_id: Optional[str] = None
    version: int = 1
    superseded_by: Optional[str] = None
    status: CapsuleStatus = CapsuleStatus.QUARANTINE

    # 触发与解法
    trigger_pattern: str = ""
    error_signature: str = ""
    solution_summary: str = ""
    solution_steps: List[str] = field(default_factory=list)
    patch_or_snippet: str = ""

    # 元数据与治理
    env: EnvSignature = field(default_factory=EnvSignature)
    evidence: Optional[VerificationEvidence] = None
    reputation: ReputationState = field(default_factory=ReputationState)
    source_agent: str = "paladin"
    ttl_days: int = 90
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS
    created_at: str = field(default_factory=lambda: _iso(datetime.now(timezone.utc)))
    history: List[Dict[str, Any]] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.capsule_id:
            self.capsule_id = make_capsule_id(self.trigger_pattern, self.error_signature, self.env.fingerprint())

    # -- 时间与生命周期 --------------------------------------------------- #
    def last_verified_at(self) -> datetime:
        verified = _parse_iso(self.evidence.verified_at) if self.evidence else None
        return verified or _parse_iso(self.created_at) or _now()

    def expires_at(self) -> datetime:
        return self.last_verified_at() + timedelta(days=self.ttl_days)

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        return _now(now) > self.expires_at()

    def _log(self, event: str, now: Optional[datetime] = None, **detail: Any) -> None:
        entry = {"at": _iso(now or datetime.now(timezone.utc)), "event": event}
        if detail:
            entry["detail"] = detail
        self.history.append(entry)

    def _recompute(self, now: Optional[datetime] = None) -> CapsuleStatus:
        now_dt = _now(now)

        # 1) 安全与连败 —— 一票否决，终态（除非显式 reinstate 且解除 unsafe 计数）
        if (
            self.reputation.reported_unsafe > 0
            or self.reputation.consecutive_failures >= MAX_CONSECUTIVE_FAILURES
            or self.reputation.effective_score(now_dt, self.half_life_days) < POISON_THRESHOLD
        ):
            self.status = CapsuleStatus.POISONED
            return self.status

        # 2) 已被新版本取代 或 TTL 过期 → 弃用
        if self.superseded_by or self.is_expired(now_dt):
            self.status = CapsuleStatus.DEPRECATED
            return self.status

        # 3) 证据不合规 → 隔离
        if not (self.evidence and self.evidence.is_valid()):
            self.status = CapsuleStatus.QUARANTINE
            return self.status

        # 4) 未获独立复现 → 隔离（核心修正：带 evidence 也不直接 ACTIVE）
        reproduced = self.evidence.reproduction_count >= 1 and self.evidence.reproduced_by_other_than(self.source_agent)
        if not reproduced:
            self.status = CapsuleStatus.QUARANTINE
            return self.status

        # 5) 声誉分达标 → 活跃，否则退回隔离
        eff = self.reputation.effective_score(now_dt, self.half_life_days)
        self.status = CapsuleStatus.ACTIVE if eff >= ACTIVE_THRESHOLD else CapsuleStatus.QUARANTINE
        return self.status

    def evaluate_status(self, now: Optional[datetime] = None) -> CapsuleStatus:
        now_dt = _now(now)
        prev = self.status
        self.reputation._materialize_decay(now_dt, self.half_life_days)
        status = self._recompute(now_dt)
        if status != prev:
            self._log("status_changed", now_dt, frm=prev.value, to=status.value)
        return status

    # -- 外部结果回报 ----------------------------------------------------- #
    def record_outcome(
        self, outcome: str, agent: Optional[str] = None, now: Optional[datetime] = None
    ) -> CapsuleStatus:
        """记录一次复用结果并即时重算状态（修正：不再与状态机脱节）。"""
        now_dt = _now(now)
        self.reputation.record(outcome, now_dt)

        # 跨 Agent 成功复现 → 计入独立复现
        if outcome == "success" and agent and agent != self.source_agent and self.evidence is not None:
            self.evidence.reproduction_count += 1
            if agent not in self.evidence.reproduced_by:
                self.evidence.reproduced_by.append(agent)
            self.evidence.verified_at = _iso(now_dt)  # 复现成功顺带续期 TTL
        self._log("outcome", now_dt, outcome=outcome, agent=agent or "unknown")
        return self.evaluate_status(now_dt)

    def report_outcome(
        self,
        outcome: str,
        evidence: Optional[VerificationEvidence] = None,
        agent: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> CapsuleStatus:
        """兼容别名：可顺带补/换一份验证证据，再上报结果并重算状态。

        注意：补了 evidence 也不会直接放行 —— 晋升 ACTIVE 仍要求跨 Agent 独立复现
        （agent 非空且 != source_agent，或证据里已有 reproduced_by）。
        """
        if evidence is not None:
            self.evidence = evidence
        return self.record_outcome(outcome, agent=agent, now=now)

    def reinstate(self, reviewer: str, now: Optional[datetime] = None) -> CapsuleStatus:
        """人工复核解封：清 unsafe 标记与连败，回到隔离区重新走验证。"""
        now_dt = _now(now)
        self.reputation.reported_unsafe = 0
        self.reputation.consecutive_failures = 0
        if self.reputation.score < NEUTRAL_SCORE:
            self.reputation.score = NEUTRAL_SCORE
            self.reputation.score_updated_at = _iso(now_dt)
        # 解封后必须重新拿独立复现证据，不能直接回 ACTIVE
        if self.evidence is not None:
            self.evidence.reproduction_count = 0
            self.evidence.reproduced_by = []
            self.evidence.verified_at = _iso(now_dt)
        self._log("reinstated", now_dt, reviewer=reviewer)
        return self.evaluate_status(now_dt)

    # -- 召回 ------------------------------------------------------------- #
    def retrievable(
        self,
        env: Optional[EnvSignature] = None,
        now: Optional[datetime] = None,
        include_quarantine: bool = False,
    ) -> Tuple[bool, str]:
        status = self.evaluate_status(now)
        if status == CapsuleStatus.POISONED:
            return False, "poisoned"
        if status == CapsuleStatus.DEPRECATED:
            return False, "deprecated"
        if status == CapsuleStatus.QUARANTINE and not include_quarantine:
            return False, "quarantine"
        if env is not None:
            tier = self.env.compat(env)
            if tier == "incompatible":
                return False, "env_incompatible"
        return True, "ok"

    def recall_weight(
        self,
        env: Optional[EnvSignature] = None,
        now: Optional[datetime] = None,
        include_quarantine: bool = False,
    ) -> float:
        ok, _ = self.retrievable(env, now, include_quarantine=include_quarantine)
        if not ok:
            return 0.0
        tier_factor = {"exact": 1.0, "compatible": 0.85, "degraded": 0.6}.get(
            self.env.compat(env) if env is not None else "compatible", 1.0
        )
        eff = self.reputation.effective_score(now, self.half_life_days)
        return round(eff * tier_factor, 4)

    # -- 版本演进 --------------------------------------------------------- #
    def new_version(self, now: Optional[datetime] = None, **overrides: Any) -> "ExperienceCapsule":
        """派生新版本：旧版标 DEPRECATED 并指向新版，新版回隔离区待复验。"""
        now_dt = _now(now)
        child = ExperienceCapsule(
            schema_version=SCHEMA_VERSION,
            capsule_id="",
            parent_id=self.capsule_id,
            version=self.version + 1,
            status=CapsuleStatus.QUARANTINE,
            trigger_pattern=overrides.pop("trigger_pattern", self.trigger_pattern),
            error_signature=overrides.pop("error_signature", self.error_signature),
            solution_summary=overrides.pop("solution_summary", self.solution_summary),
            solution_steps=list(overrides.pop("solution_steps", self.solution_steps)),
            patch_or_snippet=overrides.pop("patch_or_snippet", self.patch_or_snippet),
            env=overrides.pop("env", EnvSignature.from_dict(self.env.to_dict())),
            evidence=overrides.pop("evidence", None),
            source_agent=overrides.pop("source_agent", self.source_agent),
            ttl_days=overrides.pop("ttl_days", self.ttl_days),
            **overrides,
        )
        # 同内容派生新版本时，内容哈希会与父版本相同 -> 强制带上版本盐，避免互相覆盖
        if child.capsule_id == self.capsule_id:
            child.capsule_id = make_capsule_id(
                f"{self.capsule_id}#v{child.version}", child.error_signature, child.env.fingerprint()
            )
        self.superseded_by = child.capsule_id
        self.evaluate_status(now_dt)
        self._log("superseded", now_dt, by=child.capsule_id)
        child._log("derived_from", now_dt, parent=self.capsule_id)
        return child

    # -- 序列化 ----------------------------------------------------------- #
    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExperienceCapsule":
        data = dict(data)
        # 未知/未来字段统一收进 extra，不丢数据也不炸
        known = {
            "schema_version", "capsule_id", "parent_id", "version", "superseded_by", "status",
            "trigger_pattern", "error_signature", "solution_summary", "solution_steps",
            "patch_or_snippet", "env", "evidence", "reputation", "source_agent", "ttl_days",
            "half_life_days", "created_at", "history", "extra",
        }
        extra = dict(data.get("extra") or {})
        for k in list(data.keys()):
            if k not in known:
                extra[k] = data.pop(k)
        return cls(
            schema_version=data.get("schema_version", SCHEMA_VERSION),
            capsule_id=data.get("capsule_id", ""),
            parent_id=data.get("parent_id"),
            version=int(data.get("version", 1)),
            superseded_by=data.get("superseded_by"),
            status=CapsuleStatus(data.get("status", CapsuleStatus.QUARANTINE.value)),
            trigger_pattern=data.get("trigger_pattern", ""),
            error_signature=data.get("error_signature", ""),
            solution_summary=data.get("solution_summary", ""),
            solution_steps=list(data.get("solution_steps") or []),
            patch_or_snippet=data.get("patch_or_snippet", ""),
            env=EnvSignature.from_dict(data.get("env")),
            evidence=VerificationEvidence.from_dict(data.get("evidence")),
            reputation=ReputationState.from_dict(data.get("reputation")),
            source_agent=data.get("source_agent", "paladin"),
            ttl_days=int(data.get("ttl_days", 90)),
            half_life_days=float(data.get("half_life_days", DEFAULT_HALF_LIFE_DAYS)),
            created_at=data.get("created_at") or _iso(datetime.now(timezone.utc)),
            history=list(data.get("history") or []),
            extra=extra,
        )

    @classmethod
    def from_json(cls, raw: str) -> "ExperienceCapsule":
        return cls.from_dict(json.loads(raw))

    # -- v1 迁移 ---------------------------------------------------------- #
    @classmethod
    def migrate_v1(cls, record: Dict[str, Any], now: Optional[datetime] = None) -> "ExperienceCapsule":
        """从 v1 Experience 记录（problem_signature / repaired_code / success…）迁移。"""
        now_dt = _now(now)
        error_type = record.get("error_type", "UnknownError")
        error_message = record.get("error_message", "")
        success = bool(record.get("success", False))
        sig = normalize_error_signature(error_type, error_message)
        evidence = VerificationEvidence(
            passed=success,
            validator_version="paladin-v1-migration",
            command_or_check="migrated_from_v1",
            stdout_summary=f"v1 record success={success}",
            verified_at=record.get("timestamp") or _iso(now_dt),
            sandbox_policy_passed=success,
            reproduction_count=0,
            reproduced_by=[],
        )
        return cls(
            trigger_pattern=record.get("problem_signature", "")[:200],
            error_signature=sig,
            solution_summary=f"v1 修复记录 ({error_type})",
            patch_or_snippet=record.get("repaired_code", ""),
            evidence=evidence,
            source_agent="v1-migration",
            created_at=record.get("timestamp") or _iso(now_dt),
            history=[{"at": _iso(now_dt), "event": "migrated_from_v1"}],
            extra={"v1_tool_name": record.get("tool_name", ""), "v1_original_code": record.get("original_code", "")},
        )


# --------------------------------------------------------------------------- #
# 召回排序（供 MCP recall_experience 使用）
# --------------------------------------------------------------------------- #
def rank_for_recall(
    capsules: List[ExperienceCapsule],
    env: Optional[EnvSignature] = None,
    now: Optional[datetime] = None,
    limit: int = 5,
    include_quarantine: bool = False,
) -> List[Tuple[float, ExperienceCapsule]]:
    scored: List[Tuple[float, ExperienceCapsule]] = []
    for c in capsules:
        ok, _ = c.retrievable(env=env, now=now, include_quarantine=include_quarantine)
        if not ok:
            continue
        w = c.recall_weight(env=env, now=now, include_quarantine=include_quarantine)
        if w > 0:
            scored.append((w, c))
    scored.sort(key=lambda x: (-x[0], -x[1].reputation.success_count, x[1].capsule_id))
    return scored[:limit]


# --------------------------------------------------------------------------- #
# v1 -> v2 兼容适配（单文件自包含，供双读单写 / 离线迁移调用）
# --------------------------------------------------------------------------- #
_V1_KNOWN = {
    # 真实 v1 Experience 字段
    "problem_signature", "tool_name", "original_code", "repaired_code",
    "error_type", "error_message", "timestamp", "success",
    # 草案/常见别名
    "id", "problem", "task", "description", "error", "solution", "lesson",
    "fix", "steps", "actions", "code", "patch", "created_at",
}


def _as_steps(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [s.strip() for s in value.splitlines() if s.strip()]
    if isinstance(value, (list, tuple)):
        return [str(s) for s in value]
    return [str(value)]


def is_v2_record(raw: Dict[str, Any]) -> bool:
    """v2 记录判定：schema_version 以 2. 开头且带 capsule_id（兼容未来 2.x）。"""
    sv = str(raw.get("schema_version", ""))
    return (sv == SCHEMA_VERSION or sv.startswith("2.")) and "capsule_id" in raw


def migrate_record_to_v2(raw: Dict[str, Any]) -> ExperienceCapsule:
    """任意 v1 / v2 dict -> ExperienceCapsule（幂等）。

    - v2 记录：走 ExperienceCapsule.from_dict()，evidence/reputation/history 无损往返。
    - v1 记录：映射到 v2，未识别字段存 extra['legacy_fields']；status 一律 QUARANTINE；
      仅当存在真实 v1 验证字段（error_type / success）时才生成 evidence，且
      reproduction_count=0，不会伪造 ACTIVE。
    """
    if not isinstance(raw, dict):
        raise TypeError(f"record must be dict, got {type(raw).__name__}")

    if is_v2_record(raw):
        return ExperienceCapsule.from_dict(raw)

    trigger = str(
        raw.get("problem_signature") or raw.get("problem") or raw.get("task")
        or raw.get("description") or ""
    )
    solution = str(
        raw.get("solution") or raw.get("solution_summary") or raw.get("lesson")
        or raw.get("fix") or ""
    )
    steps = _as_steps(raw.get("steps") or raw.get("actions") or [])

    real_error_type = str(raw.get("error_type") or "")
    alias_error = str(raw.get("error") or "")
    error_message = str(raw.get("error_message") or "")
    sig_source = real_error_type or alias_error
    error_signature = normalize_error_signature(sig_source, error_message) if sig_source else ""

    if not solution and (raw.get("repaired_code") or real_error_type):
        solution = f"v1 修复记录 ({real_error_type or 'unknown'})"

    # 只有真实 v1 验证字段才生成证据；success=True 也如实记为 passed，但无独立复现
    evidence: Optional[VerificationEvidence] = None
    if "error_type" in raw or "success" in raw:
        success = bool(raw.get("success", False))
        verified_at = str(raw.get("timestamp") or raw.get("created_at") or "")
        evidence = VerificationEvidence(
            passed=success,
            validator_version="paladin-v1-migration",
            command_or_check="migrated_from_v1_record",
            stdout_summary=f"v1 success={success} tool={raw.get('tool_name', '')}",
            verified_at=verified_at or _iso(datetime.now(timezone.utc)),
            sandbox_policy_passed=success,
            reproduction_count=0,
            reproduced_by=[],
        )

    raw_id = raw.get("id") or raw.get("capsule_id")
    if raw_id:
        raw_id = str(raw_id)
        capsule_id = raw_id if raw_id.startswith("cap_") else f"cap_{raw_id}"
    else:
        capsule_id = "cap_" + hashlib.sha256(
            f"{trigger}|{error_signature}|{solution}".encode("utf-8")
        ).hexdigest()[:12]

    legacy_fields = {k: v for k, v in raw.items() if k not in _V1_KNOWN}

    env_raw = raw.get("env")
    if isinstance(env_raw, dict):
        env = EnvSignature.from_dict(env_raw)
    else:
        env = EnvSignature(os_name="any", python_version="3.10", tags=["legacy-v1"])

    patch = str(
        raw.get("patch_or_snippet") or raw.get("repaired_code")
        or raw.get("patch") or raw.get("code") or ""
    )

    created_at = str(raw.get("created_at") or raw.get("timestamp") or _iso(datetime.now(timezone.utc)))
    capsule = ExperienceCapsule(
        schema_version=SCHEMA_VERSION,
        capsule_id=capsule_id,
        parent_id=raw.get("parent_id"),
        version=int(raw.get("version", 1)),
        status=CapsuleStatus.QUARANTINE,
        trigger_pattern=trigger,
        error_signature=error_signature,
        solution_summary=solution,
        solution_steps=steps,
        patch_or_snippet=patch,
        env=env,
        evidence=evidence,
        source_agent=str(raw.get("source_agent") or "paladin-v1"),
        ttl_days=int(raw.get("ttl_days", 90)),
        created_at=created_at,
        extra={
            "migrated_from": "v1",
            "legacy_fields": legacy_fields,
            **({"v1_tool_name": raw.get("tool_name")} if raw.get("tool_name") else {}),
            **({"v1_original_code": raw.get("original_code")} if raw.get("original_code") else {}),
        },
    )
    capsule._log("migrated_from_v1")
    return capsule
