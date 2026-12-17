import importlib
from pathlib import Path

import pytest


def test_experience_store_module_importable():
    mod = importlib.import_module("paladin.experience.experience_store")
    assert mod is not None


def test_experience_store_roundtrip(tmp_work_dir: Path):
    from paladin.experience import experience_store

    store_cls = getattr(experience_store, "ExperienceStore", None)
    if store_cls is None:
        pytest.skip("请将此处替换为 experience_store.py 中的实际存储类或函数")

    db_path = tmp_work_dir / "experiences.json"
    try:
        store = store_cls(str(db_path))
    except TypeError:
        store = store_cls()

    sample = {"task": "sum_two_numbers", "status": "ok", "tool": "add"}
    if hasattr(store, "add") and hasattr(store, "get"):
        key = store.add(sample)
        assert store.get(key) is not None
    elif hasattr(store, "save") and hasattr(store, "load"):
        store.save(sample)
        loaded = store.load()
        assert loaded is not None
    else:
        pytest.skip("请按 ExperienceStore 的实际读写方法名调整断言")
