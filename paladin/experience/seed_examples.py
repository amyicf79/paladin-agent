"""防幻觉种子胶囊 —— 把真实踩过的「凭记忆编 API / 路径」写成可召回经验。

每条种子都对照仓库源码核验过（2026-12-18，paladin-agent main），写入时走真实状态机：
先落 QUARANTINE + 有效 evidence，再由独立 verifier Agent 记一次 success 晋升 ACTIVE。
种子会在 `extra` 里显式标记 `seed=True`，不伪装成线上跨 Agent 真实复现。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .capsule import (
    CapsuleStatus,
    EnvSignature,
    ExperienceCapsule,
    ReputationState,
    VerificationEvidence,
    normalize_error_signature,
)
from .store import CapsuleStore

SEED_SOURCE_AGENT = "paladin-seed"
SEED_VERIFIER_AGENT = "paladin-repo-verifier"
SEED_VALIDATOR_VERSION = "repo-verify/seed-2026-12-18"

ENV_ANY = EnvSignature(
    os_name="any",
    python_version="3.10",
    runtime_mode="stdlib",
    tags=["anti-hallucination", "repo-fact", "seed"],
)

# --------------------------------------------------------------------------- #
# 种子内容：全部来自本仓库真实踩坑记录（外部草案 / 凭记忆猜测）
# --------------------------------------------------------------------------- #
_RAW_SEEDS: List[Dict[str, Any]] = [
    {
        "trigger_pattern": (
            "凭记忆写 from paladin.entropy_budget import EntropyBudget 或 "
            "entropy_budget.estimate()，但该模块/入口不存在"
        ),
        "error_type": "HallucinatedModule",
        "error_message": "No module named 'paladin.entropy_budget'",
        "solution_summary": (
            "预算模块实际位于 paladin.gating.entropy_budget；"
            "入口是 EntropyBudget(store_path).compute_entropy() -> EntropyReport，"
            "不存在 estimate() / decide()"
        ),
        "solution_steps": [
            "先 grep 确认：grep -rn 'class EntropyBudget' paladin/",
            "导入 from paladin.gating.entropy_budget import EntropyBudget",
            "用 EntropyBudget(store_path) 构造，调用 compute_entropy() 得到 EntropyReport",
            "不要凭印象编造 estimate()/decide() 等入口，先核对源码签名",
        ],
        "patch_or_snippet": (
            "from paladin.gating.entropy_budget import EntropyBudget\n"
            "report = EntropyBudget(str(store_path)).compute_entropy()"
        ),
        "command_or_check": (
            "grep -n 'class EntropyBudget\\|def compute_entropy' paladin/gating/entropy_budget.py"
        ),
        "stdout_summary": (
            "paladin/gating/entropy_budget.py: class EntropyBudget(store_path); "
            "def compute_entropy(self) -> EntropyReport"
        ),
    },
    {
        "trigger_pattern": (
            "假设存在 paladin/metacognition_gate.py 且提供 decide()，"
            "或以为 MetacognitionGate 只能无参构造"
        ),
        "error_type": "HallucinatedModule",
        "error_message": "No module named 'paladin.metacognition_gate'",
        "solution_summary": (
            "真实路径 paladin/gating/metacognition_gate.py；"
            "入口 assess(task_signature, risk_level='normal') -> GateDecision"
            "（allow/confidence/zone/recommended_path/reason）；"
            "可传 store_path 构造独立实例"
        ),
        "solution_steps": [
            "import 路径带 gating：from paladin.gating.metacognition_gate import MetacognitionGate",
            "需要指向特定胶囊库时传 store_path=...，并设 audit_enabled=False 避免写审计日志",
            "调用 gate.assess(task_signature, risk_level='normal') 拿 GateDecision",
        ],
        "patch_or_snippet": (
            "from paladin.gating.metacognition_gate import MetacognitionGate\n"
            "gate = MetacognitionGate(audit_enabled=False, store_path=str(store_path))\n"
            "decision = gate.assess(task_signature, risk_level=\"normal\")"
        ),
        "command_or_check": (
            "grep -n 'class MetacognitionGate\\|def assess' paladin/gating/metacognition_gate.py"
        ),
        "stdout_summary": (
            "paladin/gating/metacognition_gate.py: class MetacognitionGate; "
            "def assess(self, task_signature, risk_level='normal') -> GateDecision"
        ),
    },
    {
        "trigger_pattern": (
            "假设 Experience 有 action 字段，或假设 ExperienceStore 需要额外追加 __init__ 方法"
        ),
        "error_type": "AttributeError",
        "error_message": "type object 'Experience' has no attribute 'action'",
        "solution_summary": (
            "Experience 字段只有 problem_signature / tool_name / original_code / repaired_code / "
            "error_type / error_message / timestamp / success，没有 action；"
            "ExperienceStore 是 dataclass（storage_dir / max_entries / write_v2），"
            "目录在 __post_init__ 解析，不需要自定义 __init__"
        ),
        "solution_steps": [
            "构造 Experience 时只用真实字段：problem_signature, tool_name, original_code, "
            "repaired_code, error_type, error_message, timestamp, success",
            "需要调整存储/开关时改 dataclass 字段（如 write_v2），不要新增 __init__",
            "改前先看 paladin/experience_store.py 的 dataclass 定义",
        ],
        "patch_or_snippet": (
            "from paladin.experience_store import Experience, ExperienceStore\n"
            "exp = Experience(\n"
            "    problem_signature=..., tool_name=..., original_code=..., repaired_code=...,\n"
            "    error_type=..., error_message=..., timestamp=..., success=True,\n"
            ")  # 注意：没有 action 字段"
        ),
        "command_or_check": "grep -n 'class Experience\\b\\|class ExperienceStore' paladin/experience_store.py",
        "stdout_summary": (
            "paladin/experience_store.py: @dataclass class Experience (8 fields, no action); "
            "@dataclass class ExperienceStore(storage_dir, max_entries, write_v2)"
        ),
    },
    {
        "trigger_pattern": "编造 paladin validate 命令，或以为 CLI 子命令叫 validate / check",
        "error_type": "HallucinatedCLI",
        "error_message": "invalid choice: 'validate' (choose from 'init', 'demo', 'optimize', 'run', 'migrate-experience')",
        "solution_summary": (
            "paladin/cli.py 实际子命令只有 init / demo / optimize / run / "
            "migrate-experience <store_dir> [--apply]，没有 validate；"
            "经验迁移用 migrate-experience，MCP 门禁用 python -m paladin.integrations.paladin_mcp_server"
        ),
        "solution_steps": [
            "先看 paladin/cli.py 的 add_parser(...) 再写命令",
            "离线迁移 v1 经验：python -m paladin.cli migrate-experience <store_dir>（默认 dry-run）",
            "真正写盘加 --apply（生成 .json.v1.bak 备份）",
            "MCP 门禁入口：python -m paladin.integrations.paladin_mcp_server --store ~/.paladin/capsules",
        ],
        "patch_or_snippet": "python -m paladin.cli migrate-experience ~/.paladin/capsules --apply",
        "command_or_check": "grep -n 'add_parser' paladin/cli.py",
        "stdout_summary": (
            "paladin/cli.py: init, demo, optimize, run, migrate-experience "
            "(no validate subcommand)"
        ),
    },
]


def seed_anti_hallucination(
    store: CapsuleStore, now: Optional[datetime] = None
) -> List[Dict[str, Any]]:
    """把 4 条防幻觉种子写入胶囊库（幂等）。返回每条种子的结果摘要。"""
    now_dt = now or datetime.now(timezone.utc)
    verified_at = now_dt.isoformat()
    results: List[Dict[str, Any]] = []

    for raw in _RAW_SEEDS:
        signature = normalize_error_signature(raw["error_type"], raw["error_message"])
        capsule = ExperienceCapsule(
            trigger_pattern=raw["trigger_pattern"],
            error_signature=signature,
            solution_summary=raw["solution_summary"],
            solution_steps=list(raw["solution_steps"]),
            patch_or_snippet=raw["patch_or_snippet"],
            env=ENV_ANY,
            evidence=VerificationEvidence(
                passed=True,
                validator_version=SEED_VALIDATOR_VERSION,
                command_or_check=raw["command_or_check"],
                stdout_summary=raw["stdout_summary"][:500],
                verified_at=verified_at,
                sandbox_policy_passed=True,
            ),
            reputation=ReputationState(),
            source_agent=SEED_SOURCE_AGENT,
            ttl_days=365,
            created_at=verified_at,
            extra={
                "seed": True,
                "seed_kind": "anti-hallucination",
                "verified_against": "paladin-agent main (2026-12-18)",
                # 标记来源，避免被当成真实线上经验
                "note": "maintainer-curated repo fact; promoted by local verifier for demo",
            },
        )
        existing = store.get(capsule.capsule_id)
        if existing is not None:
            results.append({
                "capsule_id": existing.capsule_id,
                "status": existing.status.value,
                "created": False,
                "trigger_pattern": existing.trigger_pattern,
            })
            continue

        # 走真实状态机：先隔离，再由独立 verifier 记一次 success → ACTIVE
        capsule.evaluate_status(now_dt)
        capsule.record_outcome("success", agent=SEED_VERIFIER_AGENT, now=now_dt)
        store.save(capsule)
        results.append({
            "capsule_id": capsule.capsule_id,
            "status": capsule.status.value,
            "created": True,
            "trigger_pattern": capsule.trigger_pattern,
        })

    return results


__all__ = [
    "ENV_ANY",
    "SEED_SOURCE_AGENT",
    "SEED_VERIFIER_AGENT",
    "seed_anti_hallucination",
]
