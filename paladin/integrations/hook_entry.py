#!/usr/bin/env python3
"""Paladin PreToolUse Hook 的独立入口（自注入仓库根到 sys.path）。

宿主（WorkBuddy / Cursor）把 Hook 配置为：

    <python.exe> <本文件绝对路径> --store <capsules 目录>

本文件只做一件事：把仓库根（paladin-agent-repo）塞进 sys.path，再原样
转发给 `paladin.integrations.paladin_hook.main()`。这样 Hook 的 command
既不需要宿主支持环境变量注入，也不依赖 pip install / 第三方库 ——
paladin_hook 的依赖链是纯标准库。

协议不变：stdin 读 JSON payload，exit 0 = 放行，exit 2 = 硬拦截（原因写
stderr）；内部错误默认 fail-open，`--strict` 切 fail-closed。
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from paladin.integrations.paladin_hook import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
