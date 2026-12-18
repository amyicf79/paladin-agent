"""腾讯文档桥接与 verify-research CLI 测试（无票据，纯函数 + 注入来源）。

不测真实 tdoc_call（CI 无票据），测的是：
  - 响应解析 JSON-RPC / id 抽取 / 优雅降级
  - CLI 把 sources JSON 串成证据卡，三态退出码正确
  - main() 作为模块入口的退出码经 sys.exit 生效（回归上轮修复）
"""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

from paladin.cli import main
from paladin.verification import ClaimStatus

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE = REPO_ROOT / "skills" / "paladin-anti-hallucination" / "scripts" / "tdoc_sources.py"


def _load_bridge():
    spec = importlib.util.spec_from_file_location("tdoc_sources", BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_extract_texts_from_jsonrpc():
    b = _load_bridge()
    rpc = {"jsonrpc": "2.0", "result": {"content": [{"type": "text", "text": '{"files":[1]}'}]}}
    assert b._extract_texts(rpc) == ['{"files":[1]}']


def test_extract_ids_nested_json():
    b = _load_bridge()
    text = json.dumps({"files": [{"file_id": "abc"}, {"file_id": "def"}]})
    assert b._extract_ids(text, "file_id") == ["abc", "def"]


def test_extract_ids_regex_fallback():
    b = _load_bridge()
    assert b._extract_ids('raw: {"file_id":"xyz",}', "file_id") == ["xyz"]


def test_emit_shape():
    b = _load_bridge()
    out = io.StringIO()
    with redirect_stdout(out):
        code = b._emit([], "no_token", 1)
    data = json.loads(out.getvalue())
    assert code == 1 and data == {"sources": [], "error": "no_token"}


def test_find_tencentdocs_explicit_or_none(tmp_path):
    b = _load_bridge()
    assert b._find_tencentdocs(str(tmp_path / "nope.py")) is None
    fake = tmp_path / "tencentdocs.py"
    fake.write_text("# stub", encoding="utf-8")
    assert b._find_tencentdocs(str(fake)) == fake


def test_bridge_no_script_degrades(tmp_path):
    b = _load_bridge()
    out = io.StringIO()
    with redirect_stdout(out):
        code = b.main(["--query", "x", "--script", str(tmp_path / "none.py")])
    data = json.loads(out.getvalue())
    assert code == 1 and data["sources"] == [] and "not found" in data["error"]


def _run_cli(*argv):
    return main(list(argv))


def test_cli_verified_exit_zero():
    out = io.StringIO()
    with redirect_stdout(out):
        rc = _run_cli(
            "verify-research", "--text", "公司成立于 1999 年",
            "--sources-json", '{"sources":[{"text":"成立于 1999 年","ref":"doc1"}]}',
        )
    assert rc == 0 and "已核实" in out.getvalue()


def test_cli_blocked_exit_one():
    out = io.StringIO()
    with redirect_stdout(out):
        rc = _run_cli(
            "verify-research", "--text", "公司成立于 1999 年",
            "--sources-json", '{"sources":[{"text":"成立于 2003 年"}]}',
        )
    assert rc == 1 and "已证伪" in out.getvalue()


def test_cli_empty_sources_unverified_exit_zero():
    out = io.StringIO()
    with redirect_stdout(out):
        rc = _run_cli(
            "verify-research", "--text", "公司成立于 1999 年",
            "--sources-json", '{"sources":[],"error":"no_token"}',
        )
    assert rc == 0 and "未核实" in out.getvalue()


def test_cli_bad_json_exit_two():
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stdout(err):
        rc = _run_cli("verify-research", "--text", "x", "--sources-json", "not-json{")
    assert rc == 2


def test_cli_sources_file_path(tmp_path):
    sf = tmp_path / "sources.json"
    sf.write_text(json.dumps({"sources": [{"text": "营收增长 30%", "ref": "d"}]}), encoding="utf-8")
    out = io.StringIO()
    with redirect_stdout(out):
        rc = _run_cli("verify-research", "--text", "营收增长 30%", "--sources-json", str(sf))
    assert rc == 0 and "已核实" in out.getvalue()


def test_module_entry_propagates_exit_code():
    """回归：python -m paladin.cli 必须把 main() 的返回码作为进程退出码。"""
    proc = subprocess.run(
        [sys.executable, "-m", "paladin.cli", "verify-research", "--text", "公司成立于 1999 年",
         "--sources-json", '{"sources":[{"text":"成立于 2003 年"}]}'],
        cwd=REPO_ROOT, capture_output=True, text=True,
        env={**dict(__import__("os").environ), "PYTHONPATH": str(REPO_ROOT)},
    )
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
