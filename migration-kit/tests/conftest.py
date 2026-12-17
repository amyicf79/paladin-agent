import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def tmp_work_dir(tmp_path: Path) -> Path:
    """为存储与校验测试提供隔离的临时工作目录。"""
    return tmp_path
