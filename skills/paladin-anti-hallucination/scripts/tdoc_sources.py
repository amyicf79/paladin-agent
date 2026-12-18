#!/usr/bin/env python3
"""腾讯文档来源桥接：检索文档并输出 sources JSON，供 paladin verify-research 消费。

零依赖（仅标准库），不在 CI 里跑（CI 无票据）。职责边界：

  本脚本只负责「取来源」——调 tencentdocs.py 的 tdoc_call：
    manage.search_file  -> 搜到文档 file_id
    get_content         -> 取文档全文 -> 作为 RetrievedSource.text

  它不做核验、不做判定（那是 paladin.verification 的事），也不硬编任何 MCP 参数：
  --search-args / --content-args 必须由调用方在「先 tdoc_schema 查过参数」后显式传入。
  这样即使工具参数变了，也不会因为本脚本里写死的猜测而静默出错。

输出（stdout，永远合法 JSON）：
  {"sources": [{"text": "...", "ref": "...", "as_of": "..."}], "error": null}
失败时 sources=[] 且 error 写明原因；退出码 0=有来源 1=无来源/失败 2=用法错误。
绝不因为取不到来源而伪造内容——取不到就是取不到。

用法示例（先查 schema，再传参）：
  python tencentdocs.py tdoc_schema tencent-docs manage.search_file
  python tdoc_sources.py --query "营收 30%" \\
      --search-args '{"query":"营收"}' --id-field file_id \\
      --content-args-template '{"file_id":"{id}"}'
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def _find_tencentdocs(explicit: Optional[str]) -> Optional[Path]:
    """定位 tencentdocs.py：显式路径 > 环境变量 > 常见的 Skill 缓存位置。"""
    # 显式指定（含环境变量）优先且确定：给了但不存在就明确失败，绝不静默
    # 回退到别处的脚本——否则会调到非预期的 token 源，属于幻觉式行为。
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_file() else None
    env = os.environ.get("TDOC_SCRIPT")
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    home = Path.home() / ".workbuddy" / "plugins" / "cache" / "workbuddy-builtin"
    if home.is_dir():
        for d in sorted(home.glob("tencent-docs-plugin/*/skills/tencent-docs"), reverse=True):
            candidate = d / "tencentdocs.py"
            if candidate.is_file():
                return candidate
    return None


def _call(script: Path, service: str, tool: str, args: Dict[str, Any], timeout: int) -> Dict[str, Any]:
    """调用 tdoc_call，返回解析后的 JSON-RPC 响应；失败抛 ValueError。"""
    proc = subprocess.run(
        [sys.executable, str(script), "tdoc_call", service, tool, json.dumps(args, ensure_ascii=False)],
        capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise ValueError(f"tdoc_call {tool} failed: {(proc.stdout or proc.stderr).strip()[:300]}")
    out = (proc.stdout or "").strip()
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        raise ValueError(f"tdoc_call {tool} returned non-JSON: {exc}: {out[:200]}") from exc
    if isinstance(data, dict) and data.get("error"):
        raise ValueError(f"tdoc_call {tool} MCP error: {data['error']}")
    return data


def _extract_texts(rpc: Dict[str, Any]) -> List[str]:
    """从 JSON-RPC 响应的 result.content[].text 里抽文本，兼容常见包装。"""
    texts: List[str] = []
    result = rpc.get("result", rpc) if isinstance(rpc, dict) else {}
    if not isinstance(result, dict):
        return texts
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                t = item.get("text")
                if isinstance(t, str) and t.strip():
                    texts.append(t)
                elif isinstance(item.get("data"), (dict, list)):
                    texts.append(json.dumps(item["data"], ensure_ascii=False))
    if not texts:
        structured = result.get("structuredContent")
        if structured is not None:
            texts.append(json.dumps(structured, ensure_ascii=False))
    return texts


def _extract_ids(text: str, field: str) -> List[str]:
    """从搜索结果的文本里抽 file_id：先当 JSON 解析，失败再逐行正则兜底。"""
    ids: List[str] = []
    try:
        from collections import deque
        data = json.loads(text)
        queue = deque([data])
        while queue and len(ids) < 50:
            node = queue.popleft()  # BFS 保序：搜索结果顺序不能被反转
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == field and isinstance(v, (str, int)) and str(v).strip():
                        ids.append(str(v).strip())
                    elif isinstance(v, (dict, list)):
                        queue.append(v)
            elif isinstance(node, list):
                queue.extend(node)
    except json.JSONDecodeError:
        import re
        for m in re.finditer(rf'"{re.escape(field)}"\s*:\s*"([^"]+)"', text):
            ids.append(m.group(1))
    # 去重保序
    seen = set()
    return [i for i in ids if not (i in seen or seen.add(i))]


def _emit(sources: List[Dict[str, str]], error: Optional[str], code: int) -> int:
    print(json.dumps({"sources": sources, "error": error}, ensure_ascii=False))
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="腾讯文档来源桥接（零依赖；需 WorkBuddy 注入票据）")
    ap.add_argument("--query", required=True, help="检索查询串（通常是待核验的断言）")
    ap.add_argument("--script", default=None, help="tencentdocs.py 显式路径")
    ap.add_argument("--service", default="tencent-docs", help="MCP service 名，默认 tencent-docs")
    ap.add_argument("--search-tool", default="manage.search_file", help="搜索工具名")
    ap.add_argument("--content-tool", default="get_content", help="取内容工具名")
    ap.add_argument("--search-args", default="{}", help="搜索工具参数 JSON（须先 tdoc_schema 查过）")
    ap.add_argument("--id-field", default="file_id", help="搜索结果里 file_id 的字段名")
    ap.add_argument("--content-args-template", default='{"file_id":"{id}"}',
                    help="取内容参数模板，{id} 会被 file_id 替换")
    ap.add_argument("--as-of", default=None, help="来源时间点，写入每条 source 的 as_of")
    ap.add_argument("--limit", type=int, default=3, help="最多取几篇文档全文")
    ap.add_argument("--timeout", type=int, default=30, help="单次 tdoc_call 超时秒数")
    args = ap.parse_args(argv)

    script = _find_tencentdocs(args.script)
    if script is None:
        return _emit([], "tencentdocs.py not found (pass --script or set TDOC_SCRIPT)", 1)

    try:
        search_args = json.loads(args.search_args)
        if not isinstance(search_args, dict):
            raise ValueError("--search-args must be a JSON object")
    except json.JSONDecodeError as exc:
        return _emit([], f"bad --search-args JSON: {exc}", 2)

    try:
        search_rpc = _call(script, args.service, args.search_tool, search_args, args.timeout)
    except (ValueError, subprocess.TimeoutExpired, OSError) as exc:
        # 票据未授权 / connector disabled 都走这里：留白，不伪造来源
        return _emit([], f"search failed: {exc}", 1)

    search_texts = _extract_texts(search_rpc)
    if not search_texts:
        return _emit([], "search returned no readable content", 1)
    ids: List[str] = []
    for t in search_texts:
        ids.extend(_extract_ids(t, args.id_field))
        if len(ids) >= args.limit:
            break
    ids = ids[:args.limit]
    if not ids:
        return _emit([], f"no {args.id_field!r} found in search result", 1)

    sources: List[Dict[str, str]] = []
    errors: List[str] = []
    for doc_id in ids:
        try:
            content_args = json.loads(args.content_args_template.replace("{id}", doc_id))
            if not isinstance(content_args, dict):
                raise ValueError("content args template must produce a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            errors.append(f"bad content template for {doc_id}: {exc}")
            continue
        try:
            content_rpc = _call(script, args.service, args.content_tool, content_args, args.timeout)
            texts = _extract_texts(content_rpc)
            if not texts:
                errors.append(f"{doc_id}: no content")
                continue
            sources.append({
                "text": "\n".join(texts)[:8000],
                "ref": f"tencent-docs://{doc_id}",
                "as_of": args.as_of or "",
            })
        except (ValueError, subprocess.TimeoutExpired, OSError) as exc:
            errors.append(f"{doc_id}: {exc}")

    if not sources:
        return _emit([], "no document content retrieved" + (f"; {'; '.join(errors)}" if errors else ""), 1)
    return _emit(sources, "; ".join(errors) if errors else None, 0)


if __name__ == "__main__":
    sys.exit(main())
