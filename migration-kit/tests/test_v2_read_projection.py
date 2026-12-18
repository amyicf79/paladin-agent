"""读取侧 v2 投影回归测试：混合 v1 + v2 样本下 semantic_search / experience_graph 行为。"""
import json
from datetime import datetime, timezone

from paladin.experience.capsule import (
    CapsuleStatus,
    EnvSignature,
    ExperienceCapsule,
    VerificationEvidence,
)
from paladin.experience.store import (
    CapsuleStore,
    iter_projected_records,
    read_projected_record,
)
from paladin.experience_graph import ExperienceGraph
from paladin.semantic_search import SemanticSearch

T0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)

V1_FILE = "calc_v1.json"


def _v1_record():
    return {
        "tool_name": "calc_csv_stats",
        "problem_signature": "ZeroDivisionError when divisor b is zero in calc_csv_stats()",
        "original_code": "def calc_csv_stats(rows, b):\n    return rows / b",
        "repaired_code": "def calc_csv_stats(rows, b):\n    return rows / b if b else 0",
        "error_type": "ZeroDivisionError",
        "error_message": "division by zero in csv stats",
        "timestamp": T0.isoformat(),
        "success": True,
    }


def _make_active_capsule(*, trigger: str, summary: str, steps, snippet: str,
                         error_signature: str, tool_name: str = "layout_guard"):
    cap = ExperienceCapsule(
        trigger_pattern=trigger,
        error_signature=error_signature,
        solution_summary=summary,
        solution_steps=list(steps),
        patch_or_snippet=snippet,
        env=EnvSignature(os_name="linux", python_version="3.12"),
        source_agent="paladin",
        extra={"tool_name": tool_name},
    )
    cap.evidence = VerificationEvidence(
        passed=True,
        validator_version="paladin-sandbox/2.0",
        command_or_check="pytest -q",
        stdout_summary="1 passed",
        verified_at=T0.isoformat(),
        sandbox_policy_passed=True,
    )
    assert cap.record_outcome("success", agent="cursor", now=T0) is CapsuleStatus.ACTIVE
    return cap


def _make_poisoned_capsule():
    cap = _make_active_capsule(
        trigger="qzxpoisonmarker panel never recovers after crash",
        summary="qzxpoisonmarker unsafe retry loop",
        steps=["retry forever"],
        snippet="while True: retry()",
        error_signature="err_qzxpoison"
    )
    cap.record_outcome("failure", agent="cursor", now=T0)
    assert cap.record_outcome("failure", agent="cursor", now=T0) is CapsuleStatus.POISONED
    return cap


def _write_mixed_store(tmp_path):
    """目录内放 1 条 v1 + active/quarantine/poisoned 各 1 条 v2。"""
    (tmp_path / V1_FILE).write_text(
        json.dumps(_v1_record(), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    active = _make_active_capsule(
        trigger="layout panel collapses when viewport height becomes zero",
        summary="set min-height on layout panel root and enable flex fallback",
        steps=["inspect computed style", "apply min-height guard", "verify flex layout"],
        snippet=".layout-panel-root { min-height: 100vh; flex: 1 1 auto; }",
        error_signature="err_layout_zero_height",
    )

    quarantine = ExperienceCapsule(
        trigger_pattern="quarantine draft marker qzxquarantine pending reproduction",
        error_signature="err_quarantine_draft",
        solution_summary="draft layout fallback not yet reproduced",
        solution_steps=["draft step"],
        patch_or_snippet="draft_patch()",
        env=EnvSignature(os_name="linux", python_version="3.12"),
        source_agent="paladin",
    )
    quarantine.evidence = VerificationEvidence(
        passed=True,
        validator_version="paladin-sandbox/2.0",
        command_or_check="pytest -q",
        stdout_summary="1 passed",
        verified_at=T0.isoformat(),
        sandbox_policy_passed=True,
    )
    quarantine.evaluate_status(T0)
    assert quarantine.status is CapsuleStatus.QUARANTINE

    poisoned = _make_poisoned_capsule()

    store = CapsuleStore(tmp_path)
    store.save(active)
    store.save(quarantine)
    store.save(poisoned)
    return {
        "v1": V1_FILE,
        "active": f"{active.capsule_id}.json",
        "quarantine": f"{quarantine.capsule_id}.json",
        "poison": f"{poisoned.capsule_id}.json",
        "active_capsule": active,
        "poison_capsule": poisoned,
    }


def test_projection_maps_v2_fields_and_filters_by_status(tmp_path):
    files = _write_mixed_store(tmp_path)

    # 默认：v1 原样 + 仅 ACTIVE v2
    default = dict(iter_projected_records(tmp_path))
    assert set(default) == {files["v1"], files["active"]}

    # v1 字段完全保真，不受 v2 过滤影响
    assert default[files["v1"]] == _v1_record()

    # v2 投影到引擎期望字段
    proj = default[files["active"]]
    assert proj["capsule_id"] == files["active_capsule"].capsule_id
    assert proj["capsule_status"] == "active"
    assert proj["tool_name"] == "layout_guard"
    assert proj["problem_signature"] == "layout panel collapses when viewport height becomes zero"
    assert proj["action"] == "set min-height on layout panel root and enable flex fallback"
    assert "min-height: 100vh" in proj["repaired_code"]
    assert proj["error_signature"] == "err_layout_zero_height"
    assert proj["success"] is True
    assert "apply min-height guard" in proj["solution_steps"]

    # 开关：quarantine / poisoned 各自按需放行
    with_q = dict(iter_projected_records(tmp_path, include_quarantine=True))
    assert set(with_q) == {files["v1"], files["active"], files["quarantine"]}
    assert with_q[files["quarantine"]]["capsule_status"] == "quarantine"

    with_p = dict(iter_projected_records(tmp_path, include_poisoned=True))
    assert set(with_p) == {files["v1"], files["active"], files["poison"]}
    assert with_p[files["poison"]]["capsule_status"] == "poisoned"

    all_records = dict(
        iter_projected_records(tmp_path, include_quarantine=True, include_poisoned=True)
    )
    assert len(all_records) == 4

    # 封装层按 filename 再读同一投影
    again = read_projected_record(tmp_path, files["active"])
    assert again == proj
    assert read_projected_record(tmp_path, files["poison"]) is None


def test_semantic_search_mixed_v1_v2_and_poison_filter(tmp_path):
    files = _write_mixed_store(tmp_path)

    engine = SemanticSearch()
    count = engine.build_index(str(tmp_path))
    assert count == 2
    assert engine._doc_count == 2

    # v2 active 胶囊可被检索，且返回投影后的字段
    v2_hits = engine.search("layout panel viewport height zero min-height flex", top_k=5)
    assert v2_hits and v2_hits[0]["filename"] == files["active"]
    assert v2_hits[0]["tool_name"] == "layout_guard"
    assert v2_hits[0]["action"].startswith("set min-height")
    assert v2_hits[0]["success"] is True

    # v1 原有检索不退化
    v1_hits = engine.search("ZeroDivisionError division by zero csv stats", top_k=5)
    assert v1_hits and v1_hits[0]["filename"] == files["v1"]
    assert v1_hits[0]["tool_name"] == "calc_csv_stats"
    assert v1_hits[0]["error_type"] == "ZeroDivisionError"

    # poisoned 毒经验默认不进入索引、不被推荐
    poison_hits = engine.search("qzxpoisonmarker", top_k=5)
    assert all(h["filename"] != files["poison"] for h in poison_hits)

    # 显式开关可放行（供调试/审计，不用于普通推荐）
    with_poison = SemanticSearch()
    assert with_poison.build_index(str(tmp_path), include_poisoned=True) == 3
    poison_enabled_hits = with_poison.search("qzxpoisonmarker", top_k=5)
    assert poison_enabled_hits and poison_enabled_hits[0]["filename"] == files["poison"]

    # quarantine 同理：默认不索引，开关打开后可见
    with_quarantine = SemanticSearch()
    assert with_quarantine.build_index(str(tmp_path), include_quarantine=True) == 3
    q_hits = with_quarantine.search("qzxquarantine draft", top_k=5)
    assert q_hits and q_hits[0]["filename"] == files["quarantine"]


def test_experience_graph_mixed_v1_v2_build_and_topo_search(tmp_path):
    files = _write_mixed_store(tmp_path)

    graph = ExperienceGraph()
    nodes = graph.build(str(tmp_path))
    assert nodes == 2
    assert set(graph._nodes) == {files["v1"], files["active"]}
    assert files["poison"] not in graph._nodes
    assert files["quarantine"] not in graph._nodes

    # v2 active 节点存在且字段投影正确
    active_node = graph._nodes[files["active"]]
    assert active_node.tool_name == "layout_guard"
    assert active_node.error_message == "err_layout_zero_height"
    assert active_node.success is True

    # 构图后可检索到 v2 胶囊
    hits = graph.topo_search("layout panel viewport height zero min-height flex", top_k=5)
    assert hits and hits[0]["filename"] == files["active"]
    assert hits[0]["tool_name"] == "layout_guard"

    # v1 原节点与检索不退化
    assert graph._nodes[files["v1"]].error_type == "ZeroDivisionError"
    v1_hits = graph.topo_search("ZeroDivisionError division by zero csv stats", top_k=5)
    assert v1_hits and v1_hits[0]["filename"] == files["v1"]

    # 毒经验不在任何推荐结果中
    poison_hits = graph.topo_search("qzxpoisonmarker", top_k=5)
    assert all(h["filename"] != files["poison"] for h in poison_hits)

    # 开关放行后可构图与检索
    graph_with_poison = ExperienceGraph()
    assert graph_with_poison.build(str(tmp_path), include_poisoned=True) == 3
    p_hits = graph_with_poison.topo_search("qzxpoisonmarker", top_k=5)
    assert p_hits and p_hits[0]["filename"] == files["poison"]


def test_experience_store_wrappers_project_v2_hits(tmp_path, monkeypatch):
    """ExperienceStore 的检索/拓扑封装二次读文件时也走 v2 投影，不返回空字段。"""
    import paladin.experience_store as es_mod

    files = _write_mixed_store(tmp_path)
    store = es_mod.ExperienceStore(storage_dir=str(tmp_path))

    monkeypatch.setattr(es_mod, "get_engine", lambda: SemanticSearch())
    hits = store.find_similar("layout", "viewport height zero min-height flex")
    v2_hit = next(h for h in hits if h.problem_signature.startswith("layout panel collapses"))
    assert v2_hit.tool_name == "layout_guard"
    assert "min-height" in v2_hit.repaired_code
    assert v2_hit.success is True
    assert all("qzxpoisonmarker" not in h.problem_signature for h in hits)

    fresh_graph = ExperienceGraph()
    monkeypatch.setattr(es_mod, "get_graph", lambda: fresh_graph)
    topo_hits = store.topo_find_similar("layout", "viewport height zero min-height flex")
    assert topo_hits and topo_hits[0].problem_signature.startswith("layout panel collapses")
    assert topo_hits[0].tool_name == "layout_guard"
    assert all(h.problem_signature != "qzxpoisonmarker panel never recovers after crash" for h in topo_hits)
    assert files["poison"] not in fresh_graph._nodes
