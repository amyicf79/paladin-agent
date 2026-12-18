"""PreToolUse 硬门禁 Hook 测试：拦截 / 放行 / Fail-Open-Strict / 片段兜底 / 子进程入口。"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from paladin.integrations.paladin_hook import main

REPO_ROOT = Path(__file__).resolve().parents[2]


def run_hook(tmp_path, payload=None, *, raw=None, strict=False):
    args = ["--store", str(tmp_path / "capsules")]
    if strict:
        args.append("--strict")
    text = raw if raw is not None else json.dumps(payload)
    err = io.StringIO()
    code = main(args, stdin=io.StringIO(text), stderr=err)
    return code, err.getvalue()


def write_payload(cwd, path, content):
    return {
        "tool_name": "Write",
        "tool_input": {"file_path": path, "content": content},
        "cwd": str(cwd),
    }


def edit_payload(cwd, path, old, new):
    return {
        "tool_name": "Edit",
        "tool_input": {"file_path": path, "old_string": old, "new_string": new},
        "cwd": str(cwd),
    }


# --------------------------------------------------------------------------- #
# Write：AST 硬拦截 / 正常放行 / 非 .py 跳过
# --------------------------------------------------------------------------- #
def test_write_dangerous_python_is_blocked(tmp_path):
    code, err = run_hook(tmp_path, write_payload(
        tmp_path, "app.py", "import os as o\no.system('ls')\n",
    ))
    assert code == 2
    assert "[paladin-gate BLOCKED]" in err
    assert "os.system" in err


def test_write_safe_python_is_allowed(tmp_path):
    code, err = run_hook(tmp_path, write_payload(
        tmp_path, "app.py", "def add(a, b):\n    return a + b\n",
    ))
    assert code == 0
    assert err == ""


def test_write_non_python_file_is_ignored(tmp_path):
    code, err = run_hook(tmp_path, write_payload(
        tmp_path, "notes.txt", "os.system('ls')\n",
    ))
    assert code == 0
    assert err == ""


# --------------------------------------------------------------------------- #
# Edit / MultiEdit：还原完整文件再扫；文件缺失时退回片段扫描
# --------------------------------------------------------------------------- #
def test_edit_reconstructs_file_and_blocks_dangerous_patch(tmp_path):
    target = tmp_path / "sample.py"
    target.write_text("import os\n\ndef f():\n    return 1\n", encoding="utf-8")

    code, err = run_hook(tmp_path, edit_payload(
        tmp_path, "sample.py", "return 1", "return os.system('ls')",
    ))
    assert code == 2
    assert "os.system" in err

    ok_code, ok_err = run_hook(tmp_path, edit_payload(
        tmp_path, "sample.py", "return 1", "return 2",
    ))
    assert ok_code == 0 and ok_err == ""


def test_edit_does_not_flag_preexisting_subprocess(tmp_path):
    # 文件里既有合法 subprocess（跑测试/CI），编辑改一行无关逻辑——
    # Hook 只扫本次改动片段，不得把既有代码一并误拦。
    target = tmp_path / "legit.py"
    target.write_text(
        "import subprocess\n\n"
        "def run_tests():\n"
        "    subprocess.run(['pytest', '-q'])\n"
        "    return 1\n",
        encoding="utf-8",
    )
    code, err = run_hook(tmp_path, edit_payload(
        tmp_path, "legit.py", "return 1", "return 2",
    ))
    assert code == 0 and err == ""


def test_edit_allows_legal_subprocess_command(tmp_path):
    # 编辑引入合法 subprocess（跑测试）——字面量安全命令，不得误拦。
    code, err = run_hook(tmp_path, edit_payload(
        tmp_path, "new.py", "", "subprocess.run(['pytest', '-q'])\n",
    ))
    assert code == 0 and err == ""


def test_multiedit_reconstructs_and_blocks(tmp_path):
    target = tmp_path / "m.py"
    target.write_text("a = 1\nb = 2\n", encoding="utf-8")
    payload = {
        "tool_name": "MultiEdit",
        "tool_input": {
            "file_path": "m.py",
            "edits": [
                {"old_string": "a = 1", "new_string": "import subprocess"},
                {"old_string": "b = 2", "new_string": "subprocess.run(['rm', '-rf', '/'])"},
            ],
        },
        "cwd": str(tmp_path),
    }
    code, err = run_hook(tmp_path, payload)
    assert code == 2
    assert "subprocess" in err


def test_missing_file_edit_snippet_fallback(tmp_path):
    # 局部片段（缩进 return）单独无法解析，但包装后合法 → 放行
    code, err = run_hook(tmp_path, edit_payload(
        tmp_path, "ghost.py", "x = 1", "    return x + 1",
    ))
    assert code == 0 and err == ""

    # 可解析的危险片段 → 拦截
    code2, err2 = run_hook(tmp_path, edit_payload(
        tmp_path, "ghost.py", "x = 1", "import os as o\no.system('ls')",
    ))
    assert code2 == 2 and "os.system" in err2

    # 无法解析且含高危模式 → 正则兜底拦截
    code3, err3 = run_hook(tmp_path, edit_payload(
        tmp_path, "ghost.py", "x = 1", "x = (\nos.system('ls')",
    ))
    assert code3 == 2
    assert "high-risk pattern" in err3


# --------------------------------------------------------------------------- #
# Bash：内联 python -c / heredoc 提取；普通命令不误伤
# --------------------------------------------------------------------------- #
def test_bash_inline_python_dangerous_blocked(tmp_path):
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "python -c \"import os as o; o.system('ls')\""},
        "cwd": str(tmp_path),
    }
    code, err = run_hook(tmp_path, payload)
    assert code == 2
    assert "os.system" in err


def test_bash_inline_python_safe_and_plain_command_pass(tmp_path):
    safe = {"tool_name": "Bash", "tool_input": {"command": "python -c \"print(1+1)\""}}
    code, err = run_hook(tmp_path, safe)
    assert code == 0 and err == ""

    plain = {"tool_name": "Bash", "tool_input": {"command": "echo hello"}}
    code2, err2 = run_hook(tmp_path, plain)
    assert code2 == 0 and err2 == ""


def test_plain_bash_command_does_not_create_store(tmp_path):
    plain = {"tool_name": "Bash", "tool_input": {"command": "echo hello"}}
    code, err = run_hook(tmp_path, plain)
    assert code == 0 and err == ""
    # 没有可扫描的 Python 目标，不创建 store 目录
    assert not (tmp_path / "capsules").exists()


def test_bash_heredoc_python_blocked(tmp_path):
    cmd = "python - <<'EOF'\nimport os as o\no.system('ls')\nEOF"
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(tmp_path)}
    code, err = run_hook(tmp_path, payload)
    assert code == 2
    assert "os.system" in err


# --------------------------------------------------------------------------- #
# Shell 工具名（Cursor 原生 beforeShellExecution 经 cursor_hook.py 归一化为 Shell）
# --------------------------------------------------------------------------- #
def test_shell_tool_name_dangerous_inline_python_blocked(tmp_path):
    payload = {
        "tool_name": "Shell",
        "tool_input": {"command": "python -c \"import os as o; o.system('ls')\""},
        "cwd": str(tmp_path),
    }
    code, err = run_hook(tmp_path, payload)
    assert code == 2
    assert "os.system" in err


def test_shell_tool_name_plain_command_pass(tmp_path):
    plain = {"tool_name": "Shell", "tool_input": {"command": "echo hello"}, "cwd": str(tmp_path)}
    code, err = run_hook(tmp_path, plain)
    assert code == 0 and err == ""


# --------------------------------------------------------------------------- #
# 非目标工具 / Fail-Open 与 Fail-Closed
# --------------------------------------------------------------------------- #
def test_non_target_tool_is_direct_pass(tmp_path):
    code, err = run_hook(tmp_path, {"tool_name": "Read", "tool_input": {"file_path": "x.py"}})
    assert code == 0 and err == ""


def test_bad_json_fail_open_by_default_and_fail_closed_when_strict(tmp_path):
    code, err = run_hook(tmp_path, raw="{not json")
    assert code == 0
    assert "[paladin-hook] internal error" in err and "fail-open" in err

    code2, err2 = run_hook(tmp_path, raw="{not json", strict=True)
    assert code2 == 2
    assert "fail-closed" in err2


def test_internal_exception_respects_strict_flag(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr("paladin.integrations.paladin_hook.PaladinTools", boom)
    payload = write_payload(tmp_path, "app.py", "print('hi')\n")

    code, err = run_hook(tmp_path, payload)
    assert code == 0 and "RuntimeError" in err and "fail-open" in err

    code2, err2 = run_hook(tmp_path, payload, strict=True)
    assert code2 == 2 and "fail-closed" in err2


def test_empty_stdin_is_allowed(tmp_path):
    code, err = run_hook(tmp_path, raw="   ")
    assert code == 0 and err == ""


# --------------------------------------------------------------------------- #
# 子进程入口（python -m paladin.integrations.paladin_hook）端到端
# --------------------------------------------------------------------------- #
def test_module_entrypoint_blocks_via_subprocess(tmp_path):
    payload = write_payload(tmp_path, "app.py", "import os as o\no.system('ls')\n")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-m", "paladin.integrations.paladin_hook",
         "--store", str(tmp_path / "capsules")],
        input=json.dumps(payload), text=True,
        capture_output=True, cwd=str(tmp_path), env=env, timeout=30,
    )
    assert proc.returncode == 2
    assert "[paladin-gate BLOCKED]" in proc.stderr
