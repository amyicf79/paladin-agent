"""ExperienceStore.add_experience 写入 Schema v2 单写与 PALADIN_WRITE_SCHEMA 回滚开关测试。"""
import json

from paladin.experience.store import read_projected_record
from paladin.experience_graph import ExperienceGraph
from paladin.experience_store import Experience, ExperienceStore
from paladin.semantic_search import SemanticSearch


def _make_exp(**overrides):
    data = dict(
        problem_signature="重组后 dispatcher 相对导入断链",
        tool_name="rewrite_imports",
        original_code="from ..codegen import generate_tool",
        repaired_code="from paladin.core.codegen import generate_tool",
        error_type="ModuleNotFoundError",
        error_message="No module named 'paladin.orchestration.codegen'",
        timestamp="2026-12-18T00:00:00+00:00",
        success=True,
    )
    data.update(overrides)
    return Experience(**data)


def test_add_experience_defaults_to_v2_quarantine_and_index_contract(tmp_path, monkeypatch):
    """默认单写 Schema v2（隔离、不伪造复现证据），且保持返回值与 index.json 契约。"""
    monkeypatch.delenv("PALADIN_WRITE_SCHEMA", raising=False)
    store = ExperienceStore(storage_dir=str(tmp_path))
    exp = _make_exp()

    filename = store.add_experience(exp)

    # 1. 返回值仍为可直接打开的相对文件名（cap_*.json）
    assert filename.startswith("cap_") and filename.endswith(".json")
    saved = json.loads((tmp_path / filename).read_text(encoding="utf-8"))

    # 2. 落盘为 Schema v2，默认隔离，声誉中性，无独立复现证据
    assert saved["schema_version"] == "2.0"
    assert saved["capsule_id"] == filename[: -len(".json")]
    assert saved["status"] == "quarantine"
    assert saved["reputation"]["score"] == 0.5
    assert saved["trigger_pattern"] == exp.problem_signature
    assert saved["patch_or_snippet"] == exp.repaired_code
    # 真实 Experience 没有 action 字段，solution_summary 兜底取 repaired_code
    assert saved["solution_summary"] == exp.repaired_code
    ev = saved["evidence"]
    assert ev["passed"] is True
    assert ev["validator_version"] == "paladin-experience-store/2.0"
    assert ev["reproduction_count"] == 0
    assert ev["reproduced_by"] == []
    assert saved["extra"]["v1_tool_name"] == "rewrite_imports"
    assert saved["extra"]["v1_error_type"] == "ModuleNotFoundError"
    assert saved["extra"]["v1_error_message"] == exp.error_message

    # 3. index.json 旧键兼容 + v2 元数据
    index_disk = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    entry = next(e for e in index_disk if e.get("file") == filename)
    assert entry["tool_name"] == "rewrite_imports"
    assert entry["error_type"] == "ModuleNotFoundError"
    assert entry["problem_signature"] == exp.problem_signature
    assert entry["success"] is True
    assert entry["schema_version"] == "2.0"
    assert entry["capsule_id"] == saved["capsule_id"]
    assert entry["status"] == "quarantine"
    assert store.index == index_disk

    # 4. 读取侧投影（默认隐藏隔离记录，显式放行后）无损还原 v1 字段
    assert read_projected_record(tmp_path, filename) is None
    projected = read_projected_record(tmp_path, filename, include_quarantine=True)
    assert projected["tool_name"] == "rewrite_imports"
    assert projected["problem_signature"] == exp.problem_signature
    assert projected["error_type"] == "ModuleNotFoundError"
    assert projected["error_message"] == exp.error_message
    assert projected["original_code"] == exp.original_code
    assert projected["repaired_code"] == exp.repaired_code
    assert projected["success"] is True
    assert projected["action"] == exp.repaired_code
    assert projected["error_signature"].startswith("err_")


def test_write_schema_env_switch_and_explicit_override(tmp_path, monkeypatch):
    """PALADIN_WRITE_SCHEMA=v1 秒级回退旧格式；显式 write_v2 优先于环境变量。"""
    monkeypatch.setenv("PALADIN_WRITE_SCHEMA", "v1")
    store = ExperienceStore(storage_dir=str(tmp_path / "mixed"))
    exp = _make_exp()

    filename = store.add_experience(exp)
    assert filename.startswith("rewrite_imports_") and not filename.startswith("cap_")
    saved = json.loads((tmp_path / "mixed" / filename).read_text(encoding="utf-8"))
    assert "schema_version" not in saved
    assert saved["problem_signature"] == exp.problem_signature
    assert saved["repaired_code"] == exp.repaired_code
    assert saved["success"] is True
    assert "schema_version" not in store.index[-1]

    # 同一个 store 实例：环境变量运行时切成 v2 立即生效（无需重建对象）
    monkeypatch.setenv("PALADIN_WRITE_SCHEMA", "v2")
    filename2 = store.add_experience(exp)
    assert filename2.startswith("cap_")
    saved2 = json.loads((tmp_path / "mixed" / filename2).read_text(encoding="utf-8"))
    assert saved2["schema_version"] == "2.0"
    assert saved2["status"] == "quarantine"

    # 显式参数优先级最高
    monkeypatch.setenv("PALADIN_WRITE_SCHEMA", "v1")
    forced_v2 = ExperienceStore(storage_dir=str(tmp_path / "forced_v2"), write_v2=True)
    assert forced_v2.add_experience(exp).startswith("cap_")
    forced_v1 = ExperienceStore(storage_dir=str(tmp_path / "forced_v1"), write_v2=False)
    assert forced_v1.add_experience(exp).startswith("rewrite_imports_")


def test_new_v2_record_hidden_by_default_and_recalled_with_include_quarantine(tmp_path, monkeypatch):
    """新写入的隔离记录默认不混入推荐；显式开启 include_quarantine 后可完整召回。"""
    import paladin.experience_store as es_mod

    monkeypatch.setenv("PALADIN_WRITE_SCHEMA", "v2")
    store = ExperienceStore(storage_dir=str(tmp_path))
    exp = _make_exp()
    filename = store.add_experience(exp)

    # 复用同一个引擎实例，确认过滤开关变化会触发索引重建而不是复用旧口径
    engine = SemanticSearch()
    monkeypatch.setattr(es_mod, "get_engine", lambda: engine)

    default_hits = store.find_similar(
        "ModuleNotFoundError", "No module named 'paladin.orchestration.codegen'"
    )
    assert default_hits == []

    q_hits = store.find_similar(
        "ModuleNotFoundError",
        "No module named 'paladin.orchestration.codegen'",
        include_quarantine=True,
    )
    assert len(q_hits) == 1
    hit = q_hits[0]
    assert hit.tool_name == "rewrite_imports"
    assert hit.problem_signature == exp.problem_signature
    assert hit.error_type == "ModuleNotFoundError"
    assert hit.error_message == exp.error_message
    assert hit.repaired_code == exp.repaired_code
    assert hit.success is True

    # 拓扑检索路径同样默认隐藏、放行后可完整回读
    graph = ExperienceGraph()
    monkeypatch.setattr(es_mod, "get_graph", lambda: graph)
    assert store.topo_find_similar(
        "ModuleNotFoundError", "No module named 'paladin.orchestration.codegen'"
    ) == []
    topo_hits = store.topo_find_similar(
        "ModuleNotFoundError",
        "No module named 'paladin.orchestration.codegen'",
        include_quarantine=True,
    )
    assert len(topo_hits) == 1
    assert topo_hits[0].tool_name == "rewrite_imports"
    assert topo_hits[0].repaired_code == exp.repaired_code
    assert (tmp_path / filename).exists()


def test_failed_experience_writes_quarantine_without_evidence(tmp_path, monkeypatch):
    """success=False 的记录不伪造验证证据，投影 success 保持 False。"""
    monkeypatch.setenv("PALADIN_WRITE_SCHEMA", "v2")
    store = ExperienceStore(storage_dir=str(tmp_path))
    exp = _make_exp(error_type="ValidationError", error_message="pytest failed", success=False)

    filename = store.add_experience(exp)
    saved = json.loads((tmp_path / filename).read_text(encoding="utf-8"))

    assert saved["status"] == "quarantine"
    assert saved["evidence"] is None
    assert saved["reputation"]["score"] == 0.5

    assert read_projected_record(tmp_path, filename) is None
    projected = read_projected_record(tmp_path, filename, include_quarantine=True)
    assert projected["capsule_status"] == "quarantine"
    assert projected["success"] is False
    assert projected["error_type"] == "ValidationError"
    assert projected["error_message"] == "pytest failed"
