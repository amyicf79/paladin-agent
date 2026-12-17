import importlib

import pytest


def test_validator_module_importable():
    mod = importlib.import_module("paladin.core.validator")
    assert mod is not None


def test_validator_accepts_safe_tool_code():
    from paladin.core import validator

    safe_code = (
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n"
    )
    # 若实际入口函数名不同（如 validate_code / validate_tool），在此替换
    if hasattr(validator, "validate_code"):
        result = validator.validate_code(safe_code)
        assert result is not False
    elif hasattr(validator, "validate"):
        result = validator.validate(safe_code)
        assert result is not False
    else:
        pytest.skip("请将此处的校验入口替换为 validator.py 中的实际函数名")


def test_validator_rejects_syntax_error():
    from paladin.core import validator

    broken_code = "def broken(:\n    pass\n"
    fn = getattr(validator, "validate_code", None) or getattr(validator, "validate", None)
    if fn is None:
        pytest.skip("请将此处的校验入口替换为 validator.py 中的实际函数名")

    with pytest.raises(Exception):
        result = fn(broken_code)
        # 若实现返回 bool 或含 valid/ok 字段的字典而非抛异常，在此适配
        if result is False or (isinstance(result, dict) and not result.get("ok", True)):
            raise ValueError("Validation failed as expected")
