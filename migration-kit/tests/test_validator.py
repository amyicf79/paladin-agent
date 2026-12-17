"""契约测试：paladin.core.validator 的真实入口是 validate_tool / Validator。"""
import importlib

import pytest


def test_validator_module_importable():
    mod = importlib.import_module("paladin.core.validator")
    assert mod is not None
    assert hasattr(mod, "validate_tool"), "缺少真实入口 validate_tool"
    assert hasattr(mod, "Validator"), "缺少 Validator 类"


def test_validator_accepts_safe_tool_code():
    from paladin.core.validator import validate_tool

    code = "def add(a: int, b: int) -> int:\n    return a + b\n"
    cases = [{"name": "sum", "args": {"a": 2, "b": 3}, "expected": 5}]
    report = validate_tool("add", code, cases)

    assert report.all_passed is True, report.summary
    assert len(report.results) == 1
    assert report.results[0].passed is True


def test_validator_reports_syntax_error_as_failed_report():
    """真实实现是返回 all_passed=False 的报告，而不是抛异常。"""
    from paladin.core.validator import validate_tool

    broken = "def broken(:\n    pass\n"
    report = validate_tool("broken", broken, [])

    assert report.all_passed is False
    assert report.results and report.results[0].passed is False
    assert "SyntaxError" in report.results[0].error_message
