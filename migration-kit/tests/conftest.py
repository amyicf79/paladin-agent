import sys
from pathlib import Path

import pytest


def _find_project_root() -> Path:
    """向上查找项目根：重组前靠根目录散落的 validator.py，重组后靠 paladin/ 包。"""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "paladin").is_dir() or (parent / "validator.py").exists():
            return parent
    return here.parent.parent


ROOT = _find_project_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def tmp_work_dir(tmp_path: Path) -> Path:
    """为存储与校验测试提供隔离的临时工作目录。"""
    return tmp_path
