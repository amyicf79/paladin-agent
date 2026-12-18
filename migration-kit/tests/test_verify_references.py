"""verify_code 存在性核验（防幻觉）+ 防幻觉种子胶囊测试。"""
from pathlib import Path

import pytest

from paladin.cli import main as cli_main
from paladin.experience.mcp_tools import PaladinTools
from paladin.experience.seed_examples import seed_anti_hallucination
from paladin.experience.store import CapsuleStore

ENV = {"os_name": "linux", "python_version": "3.12", "runtime_mode": "stdlib"}
REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def project(tmp_path):
    """一个最小真实包：pkg/__init__.py、pkg/mod.py、pkg/sub.py。"""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text(
        "class Real:\n    pass\n\n\ndef helper():\n    return 1\n", encoding="utf-8",
    )
    (pkg / "sub.py").write_text("VALUE = 1\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def tools(project):
    return PaladinTools(CapsuleStore(project / "capsules"), cwd=str(project))


# --------------------------------------------------------------------------- #
# 模块 / 符号存在性
# --------------------------------------------------------------------------- #
def test_undefined_module_is_blocked(tools):
    v = tools.verify_code({"code": "from ghost_pkg.entropy_budget import EntropyBudget\n"})
    assert v["passed"] is False
    assert v["sandbox_policy_passed"] is False
    assert any("undefined_reference" in x and "ghost_pkg.entropy_budget" in x for x in v["violations"])


def test_existing_module_and_symbols_pass(tools):
    v = tools.verify_code({"code": "import pkg.sub\nfrom pkg.mod import Real, helper\n"})
    assert v["passed"] is True
    assert v["violations"] == []


def test_missing_symbol_in_existing_module_is_blocked(tools):
    v = tools.verify_code({"code": "from pkg.mod import Ghost\n"})
    assert v["passed"] is False
    assert any("undefined_reference" in x and "no symbol 'Ghost'" in x for x in v["violations"])


def test_from_package_import_submodule_is_allowed(tools):
    v = tools.verify_code({"code": "from pkg import sub\n"})
    assert v["passed"] is True


def test_missing_module_and_symbol_get_did_you_mean_suggestions(project):
    tools = PaladinTools(CapsuleStore(project / "capsules"), cwd=str(project))

    mod = tools.verify_code({"code": "from pkg.modd import Real\n"})
    assert mod["passed"] is False
    assert any("did you mean" in x and "pkg.mod" in x for x in mod["violations"])

    sym = tools.verify_code({"code": "from pkg.mod import Rea\n"})
    assert sym["passed"] is False
    assert any("did you mean" in x and "'Real'" in x for x in sym["violations"])


def test_real_repo_suggestions_point_to_actual_api(tmp_path):
    """真实幻觉样本应给出指向真实 API 的最近邻建议。"""
    tools = PaladinTools(CapsuleStore(tmp_path / "caps"), cwd=str(REPO_ROOT))

    bad_mod = tools.verify_code({"code": "from paladin.entropy_budget import EntropyBudget\n"})
    assert bad_mod["passed"] is False
    assert any(
        "did you mean" in x and "paladin.gating.entropy_budget" in x
        for x in bad_mod["violations"]
    ), bad_mod["violations"]

    bad_sym = tools.verify_code({"code": "from paladin.experience.capsule import Experience\n"})
    assert bad_sym["passed"] is False
    assert any(
        "did you mean" in x and "ExperienceCapsule" in x
        for x in bad_sym["violations"]
    ), bad_sym["violations"]


def test_suggestions_ignore_prefix_noise_and_unrelated_names(tmp_path):
    """公共前缀 paladin. 不能把 paladin.app/cli 噪声抬到真实目标之上；无关名字不给建议。"""
    tools = PaladinTools(CapsuleStore(tmp_path / "caps"), cwd=str(REPO_ROOT))

    v = tools.verify_code({"code": "from paladin.capsule import ExperienceCapsule\n"})
    assert v["passed"] is False
    msg = next(x for x in v["violations"] if "did you mean" in x)
    assert "paladin.experience.capsule" in msg
    assert "paladin.app" not in msg and "paladin.cli" not in msg

    for code in ("from paladin.xyz import nothing\n", "import configs\n", "from myproj.core import X\n"):
        r = tools.verify_code({"code": code})
        assert r["passed"] is False, code
        assert all("did you mean" not in x for x in r["violations"]), (code, r["violations"])


def test_stdlib_imports_are_not_false_positives(tmp_path):
    tools = PaladinTools(CapsuleStore(tmp_path / "capsules"), cwd=str(tmp_path))
    code = (
        "from __future__ import annotations\n"
        "import os.path\n"
        "from pathlib import Path\n"
        "from typing import Any, Dict, Optional\n"
        "from collections import OrderedDict\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
    )
    v = tools.verify_code({"code": code})
    assert v["passed"] is True, v["violations"]


def test_relative_import_checked_when_file_path_known(project):
    tools = PaladinTools(CapsuleStore(project / "capsules"), cwd=str(project))
    use = project / "pkg" / "use.py"
    use.write_text("from .mod import Real\n", encoding="utf-8")
    assert tools.verify_code({"file_path": str(use)})["passed"] is True

    use.write_text("from .mod import Ghost\n", encoding="utf-8")
    v = tools.verify_code({"file_path": str(use)})
    assert v["passed"] is False
    assert any("undefined_reference" in x and "Ghost" in x for x in v["violations"])


def test_relative_import_without_file_context_is_skipped(tmp_path):
    tools = PaladinTools(CapsuleStore(tmp_path / "capsules"), cwd=str(tmp_path))
    v = tools.verify_code({"code": "from .whatever import X\n"})
    assert v["passed"] is True


def test_reference_check_can_be_disabled_by_policy(tools):
    v = tools.verify_code({
        "code": "from ghost_pkg import nope\n",
        "policy": {"check_references": False},
    })
    assert v["passed"] is True and v["violations"] == []


def test_reference_roots_policy_points_to_project(tmp_path):
    proj = tmp_path / "proj"
    (proj / "lib").mkdir(parents=True)
    (proj / "lib" / "localmod.py").write_text("X = 1\n", encoding="utf-8")
    tools = PaladinTools(CapsuleStore(tmp_path / "caps"), cwd=str(tmp_path))

    bad = tools.verify_code({"code": "from lib.localmod import X\n"})
    assert bad["passed"] is False

    ok = tools.verify_code({
        "code": "from lib.localmod import X\n",
        "policy": {"reference_roots": [str(proj)]},
    })
    assert ok["passed"] is True


def test_reference_violation_blocks_check_command(tools):
    v = tools.verify_code({
        "code": "from ghost_pkg import nope\n",
        "check_command": "python -c \"print('should not run')\"",
        "policy": {"allow_subprocess": True},
    })
    assert v["passed"] is False
    assert v["sandbox_policy_passed"] is False
    assert v["evidence"]["exec_ms"] == 0
    assert any("undefined_reference" in x for x in v["violations"])


def test_real_repo_hallucination_is_caught_and_real_api_passes(tmp_path):
    """本轮真实幻觉：paladin.entropy_budget 不存在；真实模块与符号应通过。"""
    tools = PaladinTools(CapsuleStore(tmp_path / "caps"), cwd=str(REPO_ROOT))
    bad = tools.verify_code({"code": "from paladin.entropy_budget import EntropyBudget\n"})
    assert bad["passed"] is False
    assert any("undefined_reference" in x for x in bad["violations"])

    ok = tools.verify_code({
        "code": (
            "from paladin.gating.entropy_budget import EntropyBudget\n"
            "from paladin.experience.capsule import ExperienceCapsule\n"
            "from paladin.experience.store import CapsuleStore\n"
        ),
    })
    assert ok["passed"] is True, ok["violations"]


def test_hook_blocks_hallucinated_import(project):
    from paladin.integrations.paladin_hook import evaluate_hook_payload

    payload = {
        "tool_name": "Write",
        "tool_input": {"file_path": "app.py", "content": "from ghost_pkg import nope\n"},
        "cwd": str(project),
    }
    code, err = evaluate_hook_payload(payload, store_dir=str(project / "capsules"))
    assert code == 2
    assert "[paladin-gate BLOCKED]" in err and "undefined_reference" in err


# --------------------------------------------------------------------------- #
# 防幻觉种子胶囊
# --------------------------------------------------------------------------- #
def test_seed_anti_hallucination_is_idempotent_and_active(tmp_path):
    store = CapsuleStore(tmp_path / "capsules")
    first = seed_anti_hallucination(store)
    assert len(first) == 4
    assert all(r["created"] and r["status"] == "active" for r in first)

    second = seed_anti_hallucination(store)
    assert len(second) == 4
    assert all(not r["created"] and r["status"] == "active" for r in second)
    assert len(list(store.path.glob("*.json"))) == 4


def test_seeded_capsules_are_recallable_via_mcp_tools(tmp_path):
    store = CapsuleStore(tmp_path / "capsules")
    seed_anti_hallucination(store)
    tools = PaladinTools(store, cwd=str(tmp_path))

    q = tools.recall_experience({"query": "entropy_budget 模块路径 不存在", "env": ENV})
    assert q["matched"] is True
    assert any("paladin.gating.entropy_budget" in c["solution_summary"] for c in q["capsules"])


def test_seed_examples_cli_subcommand(tmp_path):
    store_dir = tmp_path / "capsules"
    rc = cli_main(["seed-examples", "--store", str(store_dir)])
    assert rc == 0
    assert len(list(store_dir.glob("*.json"))) == 4


# --------------------------------------------------------------------------- #
# 属性级核验（防编造方法/字段）
# --------------------------------------------------------------------------- #
@pytest.fixture
def rich_project(tmp_path):
    """带方法/字段/dataclass/实例属性/继承/动态属性的包，用于属性级核验。"""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text(
        "from dataclasses import dataclass\n\n"
        "@dataclass\n"
        "class Item:\n"
        "    name: str\n"
        "    price: float = 0.0\n"
        "    def total(self):\n"
        "        return self.price\n\n"
        "class Service:\n"
        "    LIMIT = 10\n"
        "    def __init__(self, name):\n"
        "        self.name = name\n"
        "        self._cache = {}\n"
        "    def run(self):\n"
        "        return 1\n\n"
        "class DynamicService:\n"
        "    def __getattr__(self, name):\n"
        "        return None\n\n"
        "class Base:\n"
        "    def base_method(self):\n"
        "        pass\n\n"
        "class Child(Base):\n"
        "    def child_method(self):\n"
        "        pass\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def rich_tools(rich_project):
    return PaladinTools(CapsuleStore(rich_project / "capsules"), cwd=str(rich_project))


def test_class_method_hallucination_blocked(rich_tools):
    v = rich_tools.verify_code({"code": "from pkg.mod import Service\nService.nonexistent()\n"})
    assert v["passed"] is False
    assert any("class 'pkg.mod.Service'" in x and "nonexistent" in x for x in v["violations"])


def test_class_attribute_hallucination_blocked(rich_tools):
    v = rich_tools.verify_code({"code": "from pkg.mod import Service\nService.missing_attr\n"})
    assert v["passed"] is False
    assert any("missing_attr" in x for x in v["violations"])


def test_real_class_method_and_classvar_pass(rich_tools):
    v = rich_tools.verify_code({"code": "from pkg.mod import Service\nService.run()\nService.LIMIT\n"})
    assert v["passed"] is True, v["violations"]


def test_instance_method_hallucination_blocked(rich_tools):
    v = rich_tools.verify_code({
        "code": "from pkg.mod import Service\ns = Service('x')\ns.run()\ns.name\ns.fake_method()\n",
    })
    assert v["passed"] is False
    assert any("fake_method" in x for x in v["violations"])


def test_instance_real_init_attributes_pass(rich_tools):
    v = rich_tools.verify_code({
        "code": "from pkg.mod import Service\ns = Service('x')\nprint(s.name)\nprint(s._cache)\n",
    })
    assert v["passed"] is True, v["violations"]


def test_dataclass_fields_recognized(rich_tools):
    ok = rich_tools.verify_code({
        "code": "from pkg.mod import Item\ni = Item(name='x')\nprint(i.price)\nprint(i.total())\n",
    })
    assert ok["passed"] is True, ok["violations"]

    bad = rich_tools.verify_code({
        "code": "from pkg.mod import Item\ni = Item(name='x')\nprint(i.nonexistent_field)\n",
    })
    assert bad["passed"] is False
    assert any("nonexistent_field" in x for x in bad["violations"])


def test_dynamic_getattr_is_skipped(rich_tools):
    v = rich_tools.verify_code({
        "code": "from pkg.mod import DynamicService\nd = DynamicService()\nprint(d.anything_at_all)\n",
    })
    assert v["passed"] is True, v["violations"]


def test_inherited_methods_recognized(rich_tools):
    v = rich_tools.verify_code({
        "code": "from pkg.mod import Child\nc = Child()\nc.child_method()\nc.base_method()\n",
    })
    assert v["passed"] is True, v["violations"]


def test_reassignment_does_not_false_positive(rich_tools):
    v = rich_tools.verify_code({
        "code": "from pkg.mod import Service\ns = Service('x')\ns.run()\ns = {}\ns.get('k')\n",
    })
    assert v["passed"] is True, v["violations"]


def test_real_repo_attribute_hallucination_caught_and_real_pass(tmp_path):
    tools = PaladinTools(CapsuleStore(tmp_path / "caps"), cwd=str(REPO_ROOT))
    bad = tools.verify_code({
        "code": "from paladin.gating.entropy_budget import EntropyBudget\nEntropyBudget.estimate()\n",
    })
    assert bad["passed"] is False
    assert any("has no attribute/method 'estimate'" in x for x in bad["violations"])

    ok = tools.verify_code({
        "code": (
            "from paladin.gating.entropy_budget import EntropyBudget\n"
            "from paladin.gating.metacognition_gate import MetacognitionGate\n"
            "EntropyBudget.compute_entropy()\n"
            "MetacognitionGate.assess('t')\n"
        ),
    })
    assert ok["passed"] is True, ok["violations"]
