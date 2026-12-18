"""local_sources.py — 本地文件事实源（零依赖，CI 可跑，无需票据/网络）。

补足「事实源」的最后一块：核心库 `retrieval` 的协议是注入式的，真实检索器
目前只有腾讯文档（外部脚本、需票据）。本地文件源让 `verify-research` 在无票据、
无网络、CI 环境也能从本地文档目录检索来源，把「交证据」的成本降到「指一个目录」。

设计：
  * `LocalFileSource(paths)` 可直接当 Retriever 传给 `research_claim`（实现 `__call__`）。
  * 只扫文本文件（默认 .md/.txt/.rst/.markdown/.org/.text），跳过 .git /
    __pycache__ / .venv / node_modules 等噪声目录；读文件 `errors="replace"` 不崩。
  * 按空行切段，用「查询词元覆盖率」粗排（数字/日期原子加权），返回含可核对
    原子的相关段落；grounding 的精筛（上下文兼容 + 同值）仍由 source_grounding 做。
  * 检索失败 / 空结果一律留白（返回 []），绝不伪造来源。

铁律沿用 retrieval：检索不到来源 = unverified（留白），绝不判 blocked。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from .retrieval import RetrievedSource

_TEXT_EXT = {".md", ".txt", ".rst", ".markdown", ".org", ".text"}
_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".paladin"}
_TOK = re.compile(r"[a-zA-Z_]{2,}|[\u4e00-\u9fff]{2,}|\d+(?:\.\d+)?")
_NUM = re.compile(r"\d+(?:\.\d+)?")
_MAX_BLOCK = 6000  # 单段上限，避免整篇塞进 source_text 污染原子前缀窗口


def _tokens(text: str) -> set:
    return {t for t in _TOK.findall((text or "").lower())}


def _is_number(tok: str) -> bool:
    return bool(_NUM.fullmatch(tok))


def _blocks(text: str) -> List[str]:
    out: List[str] = []
    for raw in re.split(r"\n\s*\n", text):
        block = raw.strip()
        if not block:
            continue
        if len(block) > _MAX_BLOCK:
            block = block[:_MAX_BLOCK]
        out.append(block)
    return out


def _iter_text_files(paths: Sequence[Path], exts: set) -> Iterable[Path]:
    seen: set = set()
    for p in paths:
        p = p.expanduser()
        if p.is_file():
            if p.suffix.lower() in exts and p not in seen:
                seen.add(p)
                yield p
            continue
        if not p.is_dir():
            continue
        for f in p.rglob("*"):
            if not f.is_file() or f.suffix.lower() not in exts:
                continue
            if any(part in _SKIP_DIRS for part in f.parts):
                continue
            if f not in seen:
                seen.add(f)
                yield f


class LocalFileSource:
    """从本地目录/文件的文本里检索来源，可直接作 Retriever 注入 research_claim。"""

    def __init__(
        self,
        paths,
        *,
        extensions: Optional[Sequence[str]] = None,
        as_of: str = "",
    ):
        if isinstance(paths, (str, Path)):
            paths = [paths]
        self._paths = [Path(p) for p in paths]
        self._exts = set(extensions) if extensions else _TEXT_EXT
        self._as_of = as_of
        # 单目录时 ref 用相对路径，证据卡更可读
        self._base = self._paths[0] if len(self._paths) == 1 and self._paths[0].is_dir() else None

    def _ref(self, f: Path) -> str:
        if self._base is not None:
            try:
                return str(f.relative_to(self._base))
            except ValueError:
                return str(f)
        return str(f)

    def retrieve(self, query: str, limit: int = 3) -> List[RetrievedSource]:
        """粗检索：按查询词元覆盖率（数字加权）返回 top-k 相关段落。"""
        qt = _tokens(query)
        if not qt:
            return []
        scored: List[Tuple[float, str, str]] = []  # (score, ref, block)
        for f in _iter_text_files(self._paths, self._exts):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            ref = self._ref(f)
            for block in _blocks(text):
                bt = _tokens(block)
                s = sum(3.0 if _is_number(t) else 1.0 for t in qt if t in bt)
                if s > 0:
                    scored.append((s, ref, block))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [
            RetrievedSource(text=block, ref=ref, as_of=self._as_of)
            for _, ref, block in scored[: max(1, int(limit))]
        ]

    def __call__(self, query: str, limit: int = 3) -> List[RetrievedSource]:
        return self.retrieve(query, limit)
