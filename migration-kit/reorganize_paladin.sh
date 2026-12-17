#!/usr/bin/env bash
set -euo pipefail

# 用法:
#   bash reorganize_paladin.sh           # 仅预览 (DRY RUN)，不修改文件
#   bash reorganize_paladin.sh --apply   # 真正执行迁移
#   bash reorganize_paladin.sh --apply --with-shims  # 执行迁移并在旧 .py 位置生成兼容垫片

APPLY=false
WITH_SHIMS=false

for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=true ;;
    --with-shims) WITH_SHIMS=true ;;
    *)
      echo "未知参数: $arg"
      echo "用法: bash $0 [--apply] [--with-shims]"
      exit 1
      ;;
  esac
done

# 检测是否在 Git 仓库内，优先使用 git mv 以保留历史
USE_GIT_MV=false
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  USE_GIT_MV=true
fi

echo "=== paladin-agent 目录重组脚本 ==="
echo "模式: $([[ "$APPLY" == true ]] && echo 'APPLY (实际执行)' || echo 'DRY RUN (仅预览)')"
echo "兼容垫片: $([[ "$WITH_SHIMS" == true ]] && echo '开启' || echo '关闭')"
echo "Git 历史保留 (git mv): $USE_GIT_MV"
echo "--------------------------------"

ensure_dir() {
  local dir="$1"
  if [[ "$APPLY" == true ]]; then
    mkdir -p "$dir"
  fi
}

create_init_if_missing() {
  local dir="$1"
  local init_file="$dir/__init__.py"
  if [[ ! -f "$init_file" ]]; then
    if [[ "$APPLY" == true ]]; then
      ensure_dir "$dir"
      touch "$init_file"
      echo "[CREATE] $init_file"
    else
      echo "[DRY RUN] 将创建 $init_file"
    fi
  fi
}

move_item() {
  local src="$1"
  local dst_dir="$2"

  if [[ ! -e "$src" ]]; then
    echo "[SKIP] 未找到: $src"
    return 0
  fi

  local name
  name="$(basename "$src")"
  local dst="$dst_dir/$name"

  if [[ -e "$dst" ]]; then
    echo "[SKIP] 目标已存在: $dst"
    return 0
  fi

  if [[ "$APPLY" == true ]]; then
    ensure_dir "$dst_dir"
    if [[ "$USE_GIT_MV" == true ]]; then
      git mv "$src" "$dst"
    else
      mv "$src" "$dst"
    fi
    echo "[MOVED] $src -> $dst"
  else
    echo "[DRY RUN] 将移动 $src -> $dst"
  fi
}

create_shim() {
  local old_path="$1"
  local target_module="$2"

  if [[ "$WITH_SHIMS" != true ]]; then
    return 0
  fi

  if [[ -e "$old_path" ]]; then
    echo "[SKIP SHIM] 路径仍存在: $old_path"
    return 0
  fi

  if [[ "$APPLY" == true ]]; then
    cat > "$old_path" <<EOF
"""Compatibility shim for deprecated top-level import."""
import warnings

warnings.warn(
    "Importing '$(basename "$old_path" .py)' directly is deprecated; use '$target_module'.",
    DeprecationWarning,
    stacklevel=2,
)

from $target_module import *  # noqa: F401,F403
EOF
    echo "[SHIM] 已生成兼容垫片: $old_path -> $target_module"
  else
    echo "[DRY RUN] 将生成兼容垫片: $old_path -> $target_module"
  fi
}

# 1. 创建目标包与目录结构
TARGET_DIRS=(
  "paladin"
  "paladin/core"
  "paladin/orchestration"
  "paladin/gating"
  "paladin/experience"
  "paladin/integrations"
  "benchmarks"
  "tests"
  "docs/releases"
)

for d in "${TARGET_DIRS[@]}"; do
  if [[ "$APPLY" == true ]]; then
    ensure_dir "$d"
  fi
done

# 为 Python 包补齐 __init__.py
for pkg in "paladin" "paladin/core" "paladin/orchestration" "paladin/gating" "paladin/experience" "paladin/integrations"; do
  create_init_if_missing "$pkg"
done

echo ""
echo "--- 1. 归档 RELEASE 文件到 docs/releases/ ---"
shopt -s nullglob
for f in RELEASE_v*.md RELEASE_v*.json; do
  move_item "$f" "docs/releases"
done
shopt -u nullglob

echo ""
echo "--- 2. 迁移基准测试脚本到 benchmarks/ ---"
move_item "simulation_benchmark.py" "benchmarks"

echo ""
echo "--- 3. 迁移包入口文件到 paladin/ ---"
for f in app.py cli.py; do
  move_item "$f" "paladin"
  create_shim "$f" "paladin.${f%.py}"
done

echo ""
echo "--- 4. 迁移核心工具合成与校验模块到 paladin/core/ ---"
for f in codegen.py validator.py repair.py loader.py trace.py; do
  move_item "$f" "paladin/core"
  create_shim "$f" "paladin.core.${f%.py}"
done

echo ""
echo "--- 5. 迁移编排与模型适配目录到 paladin/orchestration/ ---"
for d in commander dispatcher models adapters; do
  move_item "$d" "paladin/orchestration"
done

echo ""
echo "--- 6. 迁移预算门控与自适应调度模块到 paladin/gating/ ---"
for f in entropy_budget.py metacognition_gate.py adaptive_epsilon.py cascade_scheduler.py; do
  move_item "$f" "paladin/gating"
  create_shim "$f" "paladin.gating.${f%.py}"
done

echo ""
echo "--- 7. 迁移经验图谱与策略评估模块到 paladin/experience/ ---"
for f in experience_graph.py experience_store.py experience_market.py strategy_optimizer.py strategy_similarity.py reputation_tracker.py; do
  move_item "$f" "paladin/experience"
  create_shim "$f" "paladin.experience.${f%.py}"
done

echo ""
echo "--- 8. 迁移外部协议与审计入口到 paladin/integrations/ ---"
for f in paladin_mcp_server.py paladin_adapter.py audit_web.py; do
  move_item "$f" "paladin/integrations"
  create_shim "$f" "paladin.integrations.${f%.py}"
done

echo ""
echo "--------------------------------"
if [[ "$APPLY" == true ]]; then
  echo "迁移完成！建议接下来："
  echo "  1. 运行 git status 检查所有变更"
  echo "  2. 视情况修正新包内的相对导入（例如 from paladin.core import validator）"
  echo "  3. 更新 pyproject.toml 中的入口点（如 paladin = \"paladin.cli:main\"）并重新执行 pip install -e ."
else
  echo "以上为预览结果，未修改任何文件。"
  echo "确认无误后执行: bash $0 --apply"
  echo "如需同时生成旧路径兼容垫片: bash $0 --apply --with-shims"
fi
