"""契约测试：paladin.experience.experience_store 的真实写入入口是 add_experience(exp)。"""
import importlib
from pathlib import Path

import pytest


def test_experience_store_module_importable():
    mod = importlib.import_module("paladin.experience.experience_store")
    assert mod is not None
    assert hasattr(mod, "ExperienceStore"), "缺少 ExperienceStore 类"
    assert hasattr(mod, "Experience"), "缺少 Experience dataclass"


def test_experience_store_roundtrip(tmp_work_dir: Path):
    from paladin.experience.experience_store import Experience, ExperienceStore

    # ExperienceStore 是 dataclass，storage_dir 可注入；绝对路径会覆盖默认相对路径
    store = ExperienceStore(storage_dir=str(tmp_work_dir))

    exp = Experience(
        problem_signature="syntax-missing-colon",
        tool_name="add",
        original_code="def add(a b):\n    return a+b\n",
        repaired_code="def add(a, b):\n    return a+b\n",
        error_type="SyntaxError",
        error_message="expected ':'",
        timestamp="2026-12-17T00:00:00",
        success=True,
    )
    filename = store.add_experience(exp)

    assert filename, "add_experience 应返回写入的文件名"
    assert (tmp_work_dir / filename).exists(), "经验文件应落盘"
    assert (tmp_work_dir / "index.json").exists(), "索引文件应落盘"
    assert any(entry.get("file") == filename for entry in store.index), "索引应记录该文件"
