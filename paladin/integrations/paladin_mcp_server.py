#!/usr/bin/env python3
"""Paladin v2.0 MCP Gate Server — stdio JSON-RPC 2.0（零第三方依赖）。

定位：AI 的门禁。5 个工具来自 `paladin.experience.mcp_tools`（已修正版），
存储走 `paladin.experience.store.CapsuleStore`（双读单写），本文件只做 MCP 协议壳：

  * initialize        —— 协商 protocolVersion，注入 INSTRUCTIONS 调用时序
  * tools/list        —— 暴露 5 个门禁工具
  * tools/call        —— 调 PaladinTools.dispatch；参数/执行错误走 result.isError
  * ping              —— 可选保活

与草稿骨架的差异（均为实测确认过的缺陷）：
  1. report_outcome 透传必填 agent，否则状态机永远无法 QUARANTINE -> ACTIVE。
  2. 经验库默认落在用户目录 `~/.paladin/capsules`（可用 --store 或环境变量
     PALADIN_CAPSULE_DIR 覆盖），不再随手写 cwd 下的 paladin_experiences.json。
  3. 直接复用 PaladinTools：record_experience 强制清零自带复现证据、
     verify_code 识别别名导入绕过、check_budget 做入参校验。

运行：python -m paladin.integrations.paladin_mcp_server [--store DIR] [--cwd DIR]
MCP 配置（示例）：
  {"mcpServers": {"paladin-gate": {
    "command": "python",
    "args": ["-m", "paladin.integrations.paladin_mcp_server", "--store", "~/.paladin/capsules"]
  }}}
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, TextIO

from paladin.experience.mcp_tools import INSTRUCTIONS, TOOLS, PaladinTools
from paladin.experience.store import CapsuleStore

SERVER_NAME = "paladin-gate"
SERVER_VERSION = "2.0.0"

# 我们只实现了 tools/list + tools/call + initialize/ping 这层公共表面，
# 这几个版本的这部分语义一致：客户端请求哪个就回显哪个，否则回最新已知版本。
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-06-18"


def _default_store_dir() -> Path:
    env = os.environ.get("PALADIN_CAPSULE_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".paladin" / "capsules"


def _ok(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


class PaladinGateServer:
    """可测试的 MCP 请求处理器：handle() 输入 JSON-RPC dict，返回响应或 None（通知）。"""

    def __init__(
        self,
        store_dir: Optional[str | Path] = None,
        cwd: Optional[str | Path] = None,
        tools: Optional[PaladinTools] = None,
    ) -> None:
        self.store_dir = (
            Path(store_dir).expanduser() if store_dir is not None else _default_store_dir()
        )
        self.tools = tools or PaladinTools(CapsuleStore(self.store_dir), cwd=str(cwd) if cwd else None)
        self._tool_names = {t["name"] for t in TOOLS}

    # -- JSON-RPC ---------------------------------------------------------- #
    def handle(self, req: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(req, dict):
            return _err(None, -32600, "Invalid Request: expected a JSON object")
        method = req.get("method")
        req_id = req.get("id")
        is_notification = "id" not in req
        params = req.get("params") or {}
        if not isinstance(params, dict):
            return _err(req_id, -32602, "Invalid params")

        if method == "initialize":
            requested = str(params.get("protocolVersion") or "")
            version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            return _ok(req_id, {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS,
            })

        if method in ("notifications/initialized", "notifications/cancelled") or is_notification:
            return None

        if method == "ping":
            return _ok(req_id, {})

        if method == "tools/list":
            return _ok(req_id, {"tools": TOOLS})

        if method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            if name not in self._tool_names:
                return _err(req_id, -32602, f"Unknown tool: {name}")
            if not isinstance(arguments, dict):
                return _err(req_id, -32602, "arguments must be an object")
            payload = self.tools.dispatch(name, arguments)
            is_error = isinstance(payload, dict) and "error" in payload
            return _ok(req_id, {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "structuredContent": payload,
                "isError": is_error,
            })

        return _err(req_id, -32601, f"Method not found: {method}")


def _write(stdout: TextIO, msg: Dict[str, Any]) -> None:
    stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    stdout.flush()


def serve(server: PaladinGateServer, stdin: TextIO, stdout: TextIO) -> None:
    """逐行读 JSON-RPC 请求并写回响应；坏 JSON 回 -32700 而不崩。"""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _write(stdout, _err(None, -32700, "Parse error"))
            continue
        resp = server.handle(req)
        if resp is not None:
            _write(stdout, resp)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Paladin v2.0 MCP gate server (stdio)")
    parser.add_argument("--store", default=None, help="经验胶囊目录（默认 ~/.paladin/capsules 或 PALADIN_CAPSULE_DIR）")
    parser.add_argument("--cwd", default=None, help="verify_code 的允许路径根目录（默认当前 cwd）")
    args = parser.parse_args(argv)
    server = PaladinGateServer(store_dir=args.store, cwd=args.cwd)
    serve(server, sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
