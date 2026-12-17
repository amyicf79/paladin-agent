"""契约测试：paladin.core.repair 的真实入口是 repair_tool / Repairer。"""
import importlib

import pytest


def test_repair_module_importable():
    mod = importlib.import_module("paladin.core.repair")
    assert mod is not None
    assert hasattr(mod, "repair_tool"), "缺少真实入口 repair_tool"
    assert hasattr(mod, "Repairer"), "缺少 Repairer 类"


def test_repair_without_adapter_returns_failed_result_gracefully():
    """无 LLM 适配器时，真实实现返回 success=False 的结果而非抛异常。"""
    from paladin.core.repair import repair_tool
    from paladin.core.validator import ValidationReport

    report = ValidationReport(tool_name="hello", code="def hello()\n    return 'hi'\n")
    report.all_passed = False

    result = repair_tool("hello", report.code, report, adapter=None)

    assert result is not None
    assert result.success is False
    assert result.error_message, "无适配器时应给出明确错误原因"
    assert "适配器" in result.error_message


def test_repair_already_passed_is_noop():
    """验证已通过时直接返回成功，不消耗修复轮次。"""
    from paladin.core.repair import repair_tool
    from paladin.core.validator import ValidationReport

    code = "def add(a, b):\n    return a + b\n"
    report = ValidationReport(tool_name="add", code=code)
    report.all_passed = True

    result = repair_tool("add", code, report, adapter=None)

    assert result.success is True
    assert result.repaired_code == code
