"""
v1.0.1 — 经验库叶片
职责：持久化存储修复历史（问题→解法），提供相似问题检索。
零依赖，纯标准库。
"""

import json
import hashlib
import os
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone

# v2 门禁：经验胶囊 Schema v2（写入默认隔离，不伪造跨 Agent 复现证据）
from paladin.experience.capsule import (
    CapsuleStatus,
    EnvSignature,
    ExperienceCapsule,
    ReputationState,
    VerificationEvidence,
    make_capsule_id,
    normalize_error_signature,
)

# v1.2: 语义检索引擎
from paladin.semantic_search import SemanticSearch, get_engine
# v1.3: 小世界拓扑引擎
from paladin.experience_graph import ExperienceGraph, get_graph
from paladin.experience.cognitive_zone import CognitiveZoneClassifier, get_classifier
from paladin.experience.dual_path import DualPathRecommender, get_recommender
from paladin.gating.metacognition_gate import MetacognitionGate, get_gate


@dataclass
class Experience:
    """单条经验记录"""
    problem_signature: str
    tool_name: str
    original_code: str
    repaired_code: str
    error_type: str
    error_message: str
    timestamp: str
    success: bool = True


# ── v2 单写适配：PALADIN_WRITE_SCHEMA 灰度/回滚开关 ───────────────────────
_V1_WRITE_MODES = {"v1", "1", "false", "legacy"}


def _should_write_v2(write_v2: Optional[bool] = None) -> bool:
    """写入格式决策：显式构造参数 > 环境变量 PALADIN_WRITE_SCHEMA > 默认 v2。

    环境变量在每次写入时实时读取，设 `PALADIN_WRITE_SCHEMA=v1` 可秒级回退到
    旧 v1 写入格式（无需重启进程或回滚代码）。
    """
    if write_v2 is not None:
        return bool(write_v2)
    env_mode = os.getenv("PALADIN_WRITE_SCHEMA", "v2").strip().lower()
    return env_mode not in _V1_WRITE_MODES


def _experience_to_capsule(exp: Any, source_agent: str = "paladin-local") -> ExperienceCapsule:
    """旧版 Experience -> Schema v2 ExperienceCapsule（写入默认隔离）。

    纪律：
    - status 恒为 QUARANTINE，reproduction_count / reproduced_by 保持为空，
      绝不伪造跨 Agent 独立复现证据；后续由 report_outcome 驱动晋升。
    - 仓库实际 Experience 没有 action 字段：优先取对象上的可选 action，
      否则用 repaired_code 作为 solution_summary 兜底（避免投影后 action 为空）。
    - v1 原始字段（tool_name / error_type / error_message / original_code /
      success）存入 extra，供 project_capsule_for_search 无损还原。
    """
    tool_name = str(getattr(exp, "tool_name", "") or "")
    problem = str(getattr(exp, "problem_signature", "") or "")
    error_type = str(getattr(exp, "error_type", "") or "")
    error_message = str(getattr(exp, "error_message", "") or "")
    original_code = str(getattr(exp, "original_code", "") or "")
    repaired_code = str(getattr(exp, "repaired_code", "") or "")
    success = bool(getattr(exp, "success", False))
    action = str(getattr(exp, "action", "") or "")
    created_at = str(getattr(exp, "timestamp", "") or datetime.now(timezone.utc).isoformat())

    error_sig = (
        normalize_error_signature(error_type, error_message)
        if (error_type or error_message)
        else ""
    )
    env = EnvSignature(os_name="any", python_version="3.10", tags=["from-experience-store"])
    # 确定性 ID（与旧 v1 的去重语义一致：同一 tool+问题+错误覆盖同一文件）
    capsule_id = make_capsule_id(f"{tool_name}|{problem}", error_sig, env.fingerprint())

    # 本地记录成功只作为“自证”证据，无独立复现，状态仍是 QUARANTINE
    evidence: Optional[VerificationEvidence] = None
    if success:
        evidence = VerificationEvidence(
            passed=True,
            validator_version="paladin-experience-store/2.0",
            command_or_check="experience_store.add_experience",
            stdout_summary=f"local record marked success=True for tool={tool_name}"[:500],
            verified_at=created_at,
            sandbox_policy_passed=True,
            reproduction_count=0,
            reproduced_by=[],
        )

    return ExperienceCapsule(
        schema_version="2.0",
        capsule_id=capsule_id,
        status=CapsuleStatus.QUARANTINE,
        trigger_pattern=problem,
        error_signature=error_sig,
        solution_summary=action or repaired_code,
        solution_steps=[action] if action else [],
        patch_or_snippet=repaired_code,
        env=env,
        evidence=evidence,
        reputation=ReputationState(score=0.5),
        source_agent=source_agent,
        created_at=created_at,
        extra={
            "v1_tool_name": tool_name,
            "v1_error_type": error_type,
            "v1_error_message": error_message,
            "v1_original_code": original_code,
            "v1_success": success,
        },
    )


@dataclass
class ExperienceStore:
    """经验库：存储和检索修复记录（读侧双读投影，写侧默认 Schema v2 单写）"""
    storage_dir: str = "experience_store"
    max_entries: int = 1000
    write_v2: Optional[bool] = None

    def __post_init__(self):
        # 使用绝对路径：基于本文件所在目录解析
        base = Path(__file__).resolve().parent
        self.path = base / self.storage_dir
        self.path.mkdir(exist_ok=True)
        self._index_file = self.path / "index.json"
        self._load_index()

    def _load_index(self):
        if self._index_file.exists():
            with open(self._index_file, 'r', encoding='utf-8') as f:
                self.index = json.load(f)
        else:
            self.index = []

    def _save_index(self):
        if len(self.index) > self.max_entries:
            self.index = self.index[-self.max_entries:]
        with open(self._index_file, 'w', encoding='utf-8') as f:
            json.dump(self.index, f, indent=2, ensure_ascii=False)

    def add_experience(self, exp: Experience) -> str:
        """写入一条经验，返回落盘文件名（对外契约不变）。

        默认写 Schema v2（QUARANTINE 隔离）；设 PALADIN_WRITE_SCHEMA=v1 或
        构造参数 write_v2=False 时回退旧 v1 写入格式。
        """
        if _should_write_v2(self.write_v2):
            return self._add_experience_v2(exp)
        return self._add_experience_v1(exp)

    def _add_experience_v2(self, exp: Experience) -> str:
        capsule = _experience_to_capsule(exp)
        filename = f"{capsule.capsule_id}.json"
        filepath = self.path / filename

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(capsule.to_dict(), f, indent=2, ensure_ascii=False)

        self.index.append({
            # 兼容旧 index.json 契约
            "file": filename,
            "tool_name": exp.tool_name,
            "error_type": exp.error_type,
            "problem_signature": exp.problem_signature,
            "success": bool(exp.success),
            "timestamp": exp.timestamp,
            # v2 元数据
            "schema_version": "2.0",
            "capsule_id": capsule.capsule_id,
            "status": capsule.status.value,
        })
        self._save_index()
        return filename

    def _add_experience_v1(self, exp: Experience) -> str:
        """旧 v1 写入路径（回滚开关用，保持与改造前逐字段一致）。"""
        hash_input = f"{exp.tool_name}:{exp.error_type}:{exp.error_message[:50]}"
        file_hash = hashlib.md5(hash_input.encode()).hexdigest()[:8]
        filename = f"{exp.tool_name}_{file_hash}.json"
        filepath = self.path / filename

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump({
                "tool_name": exp.tool_name,
                "problem_signature": exp.problem_signature,
                "original_code": exp.original_code,
                "repaired_code": exp.repaired_code,
                "error_type": exp.error_type,
                "error_message": exp.error_message,
                "timestamp": exp.timestamp,
                "success": exp.success
            }, f, indent=2, ensure_ascii=False)

        self.index.append({
            "file": filename,
            "tool_name": exp.tool_name,
            "error_type": exp.error_type,
            "timestamp": exp.timestamp
        })
        self._save_index()
        return filename

    def find_similar(self, error_type: str, error_message: str,
                     tool_name: Optional[str] = None,
                     *,
                     include_quarantine: bool = False,
                     include_poisoned: bool = False,
                     include_deprecated: bool = False) -> List[Experience]:
        """查找相似经验 — v1.2 使用语义检索替代关键词重叠

        v2 默认只检索 ACTIVE 胶囊；quarantine / poisoned / deprecated 需显式
        通过同名开关放行（放行时索引与二次回读投影使用同一组开关）。
        """
        from paladin.experience.store import read_projected_record

        results = []

        # 构建查询：结合error_type和error_message
        query = f"{error_type} {error_message}"

        # 使用语义检索（过滤开关变化时重建索引，避免复用旧口径缓存）
        engine = get_engine()
        build_key = (
            os.path.abspath(str(self.path)),
            include_quarantine,
            include_poisoned,
            include_deprecated,
        )
        if not engine._index_built or getattr(engine, "_build_key", None) != build_key:
            engine.build_index(
                str(self.path),
                include_quarantine=include_quarantine,
                include_poisoned=include_poisoned,
                include_deprecated=include_deprecated,
            )

        hits = engine.search(query, top_k=5, tool_filter=tool_name)

        for hit in hits:
            filename = hit['filename']
            data = read_projected_record(
                self.path,
                filename,
                include_quarantine=include_quarantine,
                include_poisoned=include_poisoned,
                include_deprecated=include_deprecated,
            )
            if data is None:
                continue
            results.append(Experience(
                problem_signature=data.get("problem_signature", ""),
                tool_name=data.get("tool_name", ""),
                original_code=data.get("original_code", ""),
                repaired_code=data.get("repaired_code", ""),
                error_type=data.get("error_type", ""),
                error_message=data.get("error_message", ""),
                timestamp=data.get("timestamp", ""),
                success=data.get("success", True)
            ))

        return results

    def topo_find_similar(self, error_type: str, error_message: str,
                          tool_name: Optional[str] = None,
                          top_k: int = 5,
                          *,
                          include_quarantine: bool = False,
                          include_poisoned: bool = False,
                          include_deprecated: bool = False) -> List[Experience]:
        """v1.3: 拓扑感知的相似经验查找

        使用小世界网络的社区结构和捷径路由来排序结果。
        同社区经验优先，桥梁经验次之，跨社区再次之。
        """
        query = f"{error_type} {error_message}"

        from paladin.experience.store import read_projected_record

        graph = get_graph()
        build_key = (
            os.path.abspath(str(self.path)),
            include_quarantine,
            include_poisoned,
            include_deprecated,
        )
        if not graph._built or getattr(graph._ss, "_build_key", None) != build_key:
            graph.build(
                str(self.path),
                include_quarantine=include_quarantine,
                include_poisoned=include_poisoned,
                include_deprecated=include_deprecated,
            )

        hits = graph.topo_search(query, top_k=top_k)

        results = []
        for hit in hits:
            if tool_name and tool_name not in hit.get('tool_name', ''):
                continue
            filename = hit['filename']
            data = read_projected_record(
                self.path,
                filename,
                include_quarantine=include_quarantine,
                include_poisoned=include_poisoned,
                include_deprecated=include_deprecated,
            )
            if data is None:
                continue
            exp = Experience(
                problem_signature=data.get("problem_signature", ""),
                tool_name=data.get("tool_name", ""),
                original_code=data.get("original_code", ""),
                repaired_code=data.get("repaired_code", ""),
                error_type=data.get("error_type", ""),
                error_message=data.get("error_message", ""),
                timestamp=data.get("timestamp", ""),
                success=data.get("success", True)
            )
            exp.topo_score = hit.get('topo_score', hit.get('score', 0))
            exp.community = hit.get('community', -1)
            exp.is_shortcut = hit.get('is_shortcut', False)
            results.append(exp)

        return results

    def zone_classify(self, query: str) -> dict:
        """v1.4: 认知分区 — 判断查询属于哪个区域"""
        classifier = get_classifier()
        result = classifier.classify(query, str(self.path))
        return {
            "zone": result.zone,
            "confidence": result.confidence,
            "top1_score": result.top1_score,
            "mean_score": result.mean_score,
            "coverage_count": result.coverage_count,
            "success_rate": result.history_success_rate,
            "reason": result.reason,
            "action": {
                "proficient": "直接执行（跳过检索）",
                "perplexed": "检索经验 + 验证",
                "missing": "生成新方案 + 探索",
            }.get(result.zone, "未知"),
        }

    def dual_path_recommend(self, query: str, zone: Optional[str] = None) -> Any:
        """v1.5: 双路径推荐"""
        rec = get_recommender()
        rec.build(str(self.path))
        return rec.recommend(query, zone=zone)

    def gate_assess(self, task_signature: str, risk_level: str = "normal") -> dict:
        """v1.6: 元认知门控评估"""
        gate = get_gate()
        decision = gate.assess(task_signature, risk_level=risk_level)
        return decision.to_dict()

    def get_stats(self) -> Dict[str, Any]:
        stats = {
            "total_entries": len(self.index),
            "storage_dir": str(self.path),
            "max_entries": self.max_entries,
        }
        # v1.2: 语义检索引擎状态
        try:
            engine = get_engine()
            if engine._index_built:
                stats["semantic_search"] = {
                    "doc_count": engine._doc_count,
                    "vocab_size": engine._vocab_size if hasattr(engine, '_vocab_size') else len(engine._vocab),
                }
        except Exception:
            pass
        # v1.3: 小世界网络状态
        try:
            graph = get_graph()
            if graph._built:
                gs = graph.get_stats()
                stats["experience_graph"] = {
                    "nodes": gs["nodes"],
                    "edges": gs["edges"],
                    "communities": gs["community_count"],
                    "shortcuts": gs["shortcuts"],
                    "avg_clustering": gs["avg_clustering"],
                }
        except Exception:
            pass
        return stats

    # ── 规则管理（与Experience记录独立存储） ─────────────────
    def _rules_dir(self) -> Path:
        p = self.path / "_rules"
        p.mkdir(exist_ok=True)
        return p

    def add_rule(self, rule: "Rule") -> str:
        """存储一条代码生成规则"""
        fp = self._rules_dir() / f"{rule.rule_id}.json"
        with open(fp, 'w', encoding='utf-8') as f:
            json.dump(rule.to_dict(), f, indent=2, ensure_ascii=False)
        return str(fp)

    def get_active_rules(self) -> "List[Rule]":
        """获取所有活跃规则"""
        rules = []
        rd = self._rules_dir()
        if not rd.exists():
            return rules
        for f in sorted(rd.glob("*.json")):
            with open(f, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
                rules.append(Rule.from_dict(data))
        return rules


# ── Rule 类型（代码生成规则，非修复记录） ──────────────────────────
@dataclass
class Rule:
    """代码生成规则条目"""
    rule_id: str
    principle: str
    guidelines: list
    language_bindings: dict
    prompt_template: str
    source: str
    success_count: int = 0
    fail_count: int = 0
    created_at: str = ""

    def to_dict(self):
        return {
            "rule_id": self.rule_id,
            "principle": self.principle,
            "guidelines": self.guidelines,
            "language_bindings": self.language_bindings,
            "prompt_template": self.prompt_template,
            "source": self.source,
            "success_count": self.success_count,
            "fail_count": self.fail_count,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, d):
        return cls(
            rule_id=d["rule_id"],
            principle=d["principle"],
            guidelines=d["guidelines"],
            language_bindings=d["language_bindings"],
            prompt_template=d["prompt_template"],
            source=d.get("source", ""),
            success_count=d.get("success_count", 0),
            fail_count=d.get("fail_count", 0),
            created_at=d.get("created_at", ""),
        )

    def record_success(self):
        self.success_count += 1

    def record_fail(self):
        self.fail_count += 1


_default_store = None
def get_store() -> ExperienceStore:
    global _default_store
    if _default_store is None:
        _default_store = ExperienceStore()
    return _default_store
