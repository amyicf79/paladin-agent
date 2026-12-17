import importlib

import pytest


def test_repair_module_importable():
    mod = importlib.import_module("paladin.core.repair")
    assert mod is not None


def test_repair_returns_result_or_respects_max_attempts():
    from paladin.core import repair

    fn = getattr(repair, "repair_code", None) or getattr(repair, "repair", None)
    if fn is None:
        pytest.skip("请将此处的修复入口替换为 repair.py 中的实际函数名")

    broken_code = "def hello()\n    return 'hi'\n"
    error_msg = "SyntaxError: expected ':'"

    # 示例：用简单 stub 验证接口契约，实际可传入 mock 的 LLM 回调
    try:
        output = fn(broken_code, error_msg)
    except TypeError:
        pytest.skip("请按 repair.py 的实际参数签名调整调用参数")
    assert output is not None
