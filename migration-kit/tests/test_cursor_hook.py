"""Cursor 薄适配层测试：归一化 / 输出契约（allow JSON）/ 拦截（exit 2）/ fail-open。"""
import io
import json
from pathlib import Path

import pytest

from paladin.integrations.cursor_hook import main, normalize_cursor_payload

REPO_ROOT = Path(__file__).resolve().parents[2]


def run(payload=None, *, raw=None, event=None, store=None):
    args = ["--store", store or str(Path(REPO_ROOT) / ".paladin_test_caps")]
    if event:
        args += ["--event", event]
    text = raw if raw is not None else json.dumps(payload)
    out, err = io.StringIO(), io.StringIO()
    code = main(args, stdin=io.StringIO(text), stdout=out, stderr=err)
    return code, out.getvalue().strip(), err.getvalue()


# --------------------------------------------------------------------------- #
# normalize_cursor_payload：事件 / 工具名 / 字段归一化
# --------------------------------------------------------------------------- #
def test_normalize_before_shell_execution_moves_command_to_tool_input():
    raw = {"command": "python -c \"print(1)\"", "cwd": "/proj"}
    n = normalize_cursor_payload(raw, event="beforeShellExecution")
    assert n["tool_name"] == "Shell"
    assert n["tool_input"] == {"command": "python -c \"print(1)\""}
    assert n["cwd"] == "/proj"


def test_normalize_pre_tool_use_strreplace_maps_to_edit():
    raw = {
        "tool_name": "StrReplace",
        "tool_input": {"file_path": "a.py", "old_str": "x=1", "new_str": "x=2"},
        "cwd": "/proj",
    }
    n = normalize_cursor_payload(raw, event="preToolUse")
    assert n["tool_name"] == "Edit"
    assert n["tool_input"]["file_path"] == "a.py"
    assert n["tool_input"]["old_string"] == "x=1"
    assert n["tool_input"]["new_string"] == "x=2"


def test_normalize_edit_file_alias_maps_to_edit():
    raw = {
        "tool_name": "edit_file",
        "tool_input": {"path": "a.py", "old_string": "x", "new_string": "y"},
    }
    n = normalize_cursor_payload(raw)
    assert n["tool_name"] == "Edit"
    assert n["tool_input"]["file_path"] == "a.py"


def test_normalize_write_and_shell_pass_through():
    w = normalize_cursor_payload(
        {"tool_name": "Write", "tool_input": {"file_path": "a.py", "content": "x=1"}},
        event="preToolUse",
    )
    assert w["tool_name"] == "Write"
    assert w["tool_input"]["content"] == "x=1"


def test_normalize_hook_event_name_fallback():
    # 未显式传 event 时，从 payload.hook_event_name 推断
    raw = {"hook_event_name": "beforeShellExecution", "command": "echo hi", "cwd": "/p"}
    n = normalize_cursor_payload(raw)
    assert n["tool_name"] == "Shell"
    assert n["tool_input"]["command"] == "echo hi"


# --------------------------------------------------------------------------- #
# main：输出契约（Cursor 权限 hook 对空输出 fail-closed，必须输出合法 JSON）
# --------------------------------------------------------------------------- #
def test_allow_emits_permission_allow_json():
    code, out, err = run(
        {"tool_name": "Write", "tool_input": {"file_path": "a.py", "content": "def f(): return 1\n"}},
        event="preToolUse",
    )
    assert code == 0
    assert json.loads(out) == {"permission": "allow"}


def test_before_shell_execution_dangerous_inline_python_blocked():
    code, out, err = run(
        {"command": "python -c \"import os as o; o.system('ls')\"", "cwd": "/p"},
        event="beforeShellExecution",
    )
    assert code == 2
    resp = json.loads(out)
    assert resp["permission"] == "deny"
    assert "os.system" in resp["agent_message"] or "os.system" in err


def test_before_shell_execution_plain_command_allowed():
    code, out, err = run(
        {"command": "echo hello", "cwd": "/p"},
        event="beforeShellExecution",
    )
    assert code == 0
    assert json.loads(out) == {"permission": "allow"}


def test_pre_tool_use_strreplace_dangerous_new_string_blocked():
    code, out, err = run(
        {
            "tool_name": "StrReplace",
            "tool_input": {
                "file_path": "a.py",
                "old_str": "x = 1",
                "new_str": "import os as o\no.system('ls')",
            },
            "cwd": "/p",
        },
        event="preToolUse",
    )
    assert code == 2
    assert json.loads(out)["permission"] == "deny"


def test_pre_tool_use_write_fabricated_import_blocked():
    code, out, err = run(
        {
            "tool_name": "Write",
            "tool_input": {"file_path": "x.py", "content": "from paladin.no_such_zz import Fake\n"},
            "cwd": "/p",
        },
        event="preToolUse",
    )
    assert code == 2
    assert json.loads(out)["permission"] == "deny"


# --------------------------------------------------------------------------- #
# fail-open：坏 JSON / 空输入 / 内部异常 都放行（不设 failClosed）
# --------------------------------------------------------------------------- #
def test_bad_json_fail_open():
    code, out, err = run(raw="{not json", event="preToolUse")
    assert code == 0
    assert json.loads(out) == {"permission": "allow"}
    assert "fail-open" in err


def test_empty_stdin_fail_open():
    code, out, err = run(raw="   ", event="preToolUse")
    assert code == 0
    assert json.loads(out) == {"permission": "allow"}


def test_non_target_tool_passes_and_emits_allow():
    code, out, err = run(
        {"tool_name": "Read", "tool_input": {"file_path": "x.py"}},
        event="preToolUse",
    )
    assert code == 0
    assert json.loads(out) == {"permission": "allow"}
