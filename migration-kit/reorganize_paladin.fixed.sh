#!/usr/bin/env bash
set -euo pipefail

# 修正版：在原脚本基础上修复 5 处会导致迁移失败或留暗雷的问题。
# 用法:
#   bash reorganize_paladin.fixed.sh                    # DRY RUN
#   bash reorganize_paladin.fixed.sh --apply            # 执行迁移
#   bash reorganize_paladin.fixed.sh --apply --with-shims

APPLY=false
WITH_SHIMS=false
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=true ;;
    --with-shims) WITH_SHIMS=true ;;
    *) echo "未知参数: $arg"; echo "用法: bash $0 [--apply] [--with-shims]"; exit 1 ;;
  esac
done

USE_GIT_MV=false
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  USE_GIT_MV=true
fi

echo "=== paladin-agent 目录重组脚本（修正版）==="
echo "模式: $([[ "$APPLY" == true ]] && echo 'APPLY' || echo 'DRY RUN')"
echo "兼容垫片: $([[ "$WITH_SHIMS" == true ]] && echo '开启' || echo '关闭')"
echo "Git: $USE_GIT_MV"
echo "--------------------------------"

ensure_dir() { [[ "$APPLY" == true ]] && mkdir -p "$1" || true; }

# [修复 3] 空 __init__.py 会让 `from paladin import create_app` 直接 ImportError。
# 根包写入 PEP 562 懒加载 __getattr__，避免循环依赖与全量 import 开销；子包写 docstring。
init_content() {
  local dir="$1"
  if [[ "$dir" == "paladin" ]]; then
    cat <<'PY'
"""Paladin runtime package."""

__all__ = ["create_app"]


def __getattr__(name):  # PEP 562: lazy, avoids circular import
    if name == "create_app":
        from .app import create_app
        return create_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
PY
  else
    printf '"""%s subpackage."""\n' "$(basename "$dir")"
  fi
}

create_init_if_missing() {
  local dir="$1" init_file="$1/__init__.py"
  [[ -f "$init_file" ]] && return 0
  if [[ "$APPLY" == true ]]; then
    ensure_dir "$dir"
    init_content "$dir" > "$init_file"
    echo "[CREATE] $init_file"
  else
    echo "[DRY RUN] 将创建 $init_file"
  fi
}

# [修复 1] 原脚本用 git mv 搬运 untracked 文件会 fatal 并因 set -e 中断。
# 先判断是否被 git 跟踪，未跟踪则退回普通 mv。
do_move() {
  local src="$1" dst="$2"
  if [[ "$APPLY" != true ]]; then return 0; fi
  ensure_dir "$(dirname "$dst")"
  if [[ "$USE_GIT_MV" == true ]] && git ls-files --error-unmatch "$src" >/dev/null 2>&1; then
    git mv "$src" "$dst"
  else
    mv "$src" "$dst"
  fi
}

# move_item 返回 0 表示“已移动 / 将移动”，1 表示跳过。
move_item() {
  local src="$1" dst_dir="$2"
  if [[ ! -e "$src" ]]; then echo "[SKIP] 未找到: $src"; return 1; fi
  local dst="$dst_dir/$(basename "$src")"
  if [[ -e "$dst" ]]; then echo "[SKIP] 目标已存在: $dst"; return 1; fi
  if [[ "$APPLY" == true ]]; then
    do_move "$src" "$dst"
    echo "[MOVED] $src -> $dst"
  else
    echo "[DRY RUN] 将移动 $src -> $dst"
  fi
  return 0
}

# [修复 2] 原 shim 用 `from X import *`：依赖 __all__，会丢下划线符号；
# 若旧模块有模块级注册副作用，新旧路径各 import 一次 = 注册两次。
# 改用 sys.modules 别名：旧名直接指向新模块对象，符号 100% 保留、副作用只执行一次。
create_shim() {
  local old_path="$1" target_module="$2" moved="$3"
  [[ "$WITH_SHIMS" == true ]] || return 0
  [[ "$moved" == 0 ]] || return 0
  # [修复 4] 原脚本 DRY RUN 下旧文件仍在，误判为“路径仍存在”而不预览 shim。
  if [[ "$APPLY" == true && -e "$old_path" ]]; then
    echo "[SKIP SHIM] 路径仍存在: $old_path"; return 0
  fi
  if [[ "$APPLY" == true ]]; then
    cat > "$old_path" <<EOF
"""Deprecated compatibility alias for '$(basename "$old_path" .py)'."""
import sys as _sys
import warnings as _warnings

_warnings.warn(
    "Importing '$(basename "$old_path" .py)' directly is deprecated; "
    "use '$target_module'.",
    DeprecationWarning,
    stacklevel=2,
)
import $target_module as _target  # noqa: E402

# 符号 100% 保留（含下划线成员），且模块体只执行一次，杜绝重复注册副作用。
_sys.modules[__name__] = _target
EOF
    echo "[SHIM] $old_path -> $target_module"
  else
    echo "[DRY RUN] 将生成 shim: $old_path -> $target_module"
  fi
}

# 统一“移动 + 可选 shim”
migrate() {
  local src="$1" dst_dir="$2" target="$3"
  local moved=1
  move_item "$src" "$dst_dir" && moved=0
  if [[ -n "$target" ]]; then create_shim "$src" "$target" "$moved"; fi
}

TARGET_DIRS=(paladin paladin/core paladin/orchestration paladin/gating paladin/experience paladin/integrations benchmarks tests docs/releases)
for d in "${TARGET_DIRS[@]}"; do ensure_dir "$d"; done
for pkg in paladin paladin/core paladin/orchestration paladin/gating paladin/experience paladin/integrations; do
  create_init_if_missing "$pkg"
done

echo ""; echo "--- 1. 归档 RELEASE 文件 ---"
shopt -s nullglob
for f in RELEASE_v*.md RELEASE_v*.json; do move_item "$f" "docs/releases" || true; done
shopt -u nullglob

echo ""; echo "--- 2. benchmark ---"
migrate "simulation_benchmark.py" "benchmarks" ""

echo ""; echo "--- 3. 包入口 ---"
for f in app.py cli.py; do migrate "$f" "paladin" "paladin.${f%.py}"; done

echo ""; echo "--- 4. core ---"
for f in codegen.py validator.py repair.py loader.py trace.py; do
  migrate "$f" "paladin/core" "paladin.core.${f%.py}"
done

echo ""; echo "--- 5. orchestration ---"
for d in commander dispatcher models adapters; do move_item "$d" "paladin/orchestration" || true; done

echo ""; echo "--- 6. gating ---"
for f in entropy_budget.py metacognition_gate.py adaptive_epsilon.py cascade_scheduler.py; do
  migrate "$f" "paladin/gating" "paladin.gating.${f%.py}"
done

echo ""; echo "--- 7. experience ---"
for f in experience_graph.py experience_store.py experience_market.py strategy_optimizer.py strategy_similarity.py reputation_tracker.py; do
  migrate "$f" "paladin/experience" "paladin.experience.${f%.py}"
done

echo ""; echo "--- 8. integrations ---"
for f in paladin_mcp_server.py paladin_adapter.py audit_web.py; do
  migrate "$f" "paladin/integrations" "paladin.integrations.${f%.py}"
done

echo ""; echo "--------------------------------"
if [[ "$APPLY" == true ]]; then
  echo "迁移完成。下一步（按顺序）："
  echo "  1. python3 rewrite_imports.py --apply   # 批量改内部 import（默认 dry-run）"
  echo "  2. python3 benchmarks/simulation_benchmark.py  # 验证 sys.path（必要时加 bootstrap）"
  echo "  3. pytest                               # smoke test 必须先过"
  echo "  4. 更新 pyproject.toml 入口: paladin = \"paladin.cli:main\"; pip install -e ."
  echo "  5. git status 人工复核后再 commit"
  echo ""
  echo "[安全回滚] 仅用 'git reset --hard HEAD' —— 不要用 'git clean -fd'，"
  echo "  它会连本脚本、新测试文件等所有 untracked 文件一起删除。"
else
  echo "以上为预览，未改动任何文件。确认后: bash $0 --apply --with-shims"
fi
