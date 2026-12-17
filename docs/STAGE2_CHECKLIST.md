# 阶段 2 落地清单（本地预演通过 · 待确认后推送）

> 基线：`main` = `41ae45d`（CI 真红：`No module named 'paladin'`，这是预期的真红）
> 本地预演：模拟重组后 8/8 passed、`import paladin` 成功导出 10 个公开符号。
> 结论：按下面 4 次提交推到 `main`，CI 的 gate 会自动从跳过变为真跑测试。

---

## 0. 本地已备好的改动（已工作区，未 commit / 未 push）

| 文件 | 改动 | 归属提交 |
| --- | --- | --- |
| `migration-kit/rewrite_imports.py` | ① ROOT 上溯仓库根；② `MODULE_MAP` 40 模块全量；③ `from_repl` 补回 head；④ 新增 `from paladin.<旧路径>` 重写；⑤ 新增字符串动态路径重写（含 `__init__.py` 特判只改字符串） | 提交 3 |
| `__init__.py` | `from paladin.X import` → `from .X import`（相对导入，搬家后成为 `paladin/__init__.py`） | 提交 3 |
| `migration-kit/tests/test_experience_store.py` | 两处 `paladin.experience.experience_store` → `paladin.experience_store`（含 docstring） | 提交 3 |
| `docs/RESTRUCTURE_PLAN.md` | 目标目录树 + 40 模块归属表定稿、三类 import 改写说明、复核记录 | 提交 3 |
| `docs/STAGE2_CHECKLIST.md` | 本清单 | 提交 3 |

当前 dry-run 实测：**94 处替换 / 20 个文件**；替换目标 27 个唯一模块路径全部可定位、零悬空。

---

## 1. 提交 1：归档 RELEASE 文件（零风险）

```bash
mkdir -p docs/releases
git mv RELEASE_v*.md RELEASE_v*.json docs/releases/
# 检查是否有文档链接引用旧路径后同步（此前全局 grep 仅 RESTRUCTURE_PLAN 提及，无外部链接）
git status --short
git commit -m "chore: move RELEASE_v* archives to docs/releases/"
```

## 2. 提交 2：benchmark 脚本迁移（低风险）

```bash
mkdir -p benchmarks
git mv simulation_benchmark.py benchmarks/
git mv trinity_demo.py benchmarks/
# README 第 63 行运行命令同步：
#   python3 simulation_benchmark.py
#   -> python3 benchmarks/simulation_benchmark.py
git commit -m "chore: move benchmark/demo scripts to benchmarks/"
```

`simulation_benchmark.py` 只 import 标准库（json/math/random/typing），移动后独立运行不受 `sys.path` 影响；`trinity_demo.py` 会 import `paladin.*`，独立运行需 `PYTHONPATH=.` 或先 `pip install -e .`。

## 3. 提交 3：paladin 包核心搬迁 + import 重写（核心）

```bash
mkdir -p paladin/core paladin/orchestration paladin/gating paladin/experience paladin/integrations

# 根 __init__.py 先搬为包初始化（用相对导入的版本）
git mv __init__.py paladin/__init__.py

# 顶层：入口 + 公开 API 契约模块
git mv app.py cli.py config.py semantic_search.py experience_graph.py experience_store.py strategy_optimizer.py paladin/

# core
git mv codegen.py validator.py repair.py loader.py trace.py paladin/core/

# orchestration：4 个子包目录 + 4 个扁平模块
git mv commander dispatcher models adapters paladin/orchestration/
git mv agent_bid.py agent_registry.py market_scheduler.py multi_agent_arbiter.py paladin/orchestration/

# gating
git mv entropy_budget.py metacognition_gate.py adaptive_epsilon.py cascade_scheduler.py adaptive_governance.py env_classifier.py quality_gate.py paladin/gating/

# experience（experience_graph/experience_store/strategy_optimizer 留顶层，不在这批）
git mv experience_market.py strategy_similarity.py reputation_tracker.py cognitive_zone.py dual_path.py strategy_registry.py paladin/experience/

# integrations
git mv paladin_mcp_server.py paladin_adapter.py audit_web.py openworker_executor.py trinity_bus.py paladin/integrations/

# 子包 __init__.py（文档字符串即可）
for p in core orchestration gating experience integrations; do
  printf '"""%s subpackage."""\n' "$p" > "paladin/$p/__init__.py"
done

# 批量改写 import（先看预览，再写入）
python migration-kit/rewrite_imports.py            # 期望：94 处 / 20 文件，DRY RUN
python migration-kit/rewrite_imports.py --apply
```

验收（必须先过再提交）：

```bash
python -c "import paladin; print(paladin.__all__)"     # 10 个公开符号，无 ImportError
python -c "import paladin.core.validator"              # 依赖链全部打通
cd migration-kit && python -m pytest -q                # 期望：8 passed
```

提交时把这批本地 prep 改动一起纳入（具体文件见第 0 节）。**不要**默认开 `--with-shims`；需要旧根路径兼容再单独加。

```bash
git add -A
git commit -m "refactor: gather runtime into paladin package (40 modules) and rewrite imports"
```

## 4. 提交 4：打包与入口配置（收尾）

`pyproject.toml` 增加显式 wheel 打包声明（项目名 `paladin-ai` 与包名 `paladin` 不一致，hatchling 自动发现会失败）：

```toml
[tool.hatch.build.targets.wheel]
packages = ["paladin"]
```

验证：

```bash
python -m pip install -e .          # 需网络装 hatchling，或本地已有构建依赖
paladin --help                      # CLI 入口 paladin.cli:main 可用
python migration-kit/rewrite_imports.py   # 复跑应 0 处（幂等）
git commit -am "build: declare paladin wheel package and verify entrypoint"
```

推送到远程：

```bash
git push origin main
```

CI 观察：`Actions` 中该次运行应不再是 “skipping smoke tests”，而是 matrix 3.10/3.11/3.12 全绿。

---

## 5. 遗留项 / 后续清理备注（不阻塞 CI 转绿）

1. **`cli.py` 的 `_TEMPLATE` 字符串仍是旧路径**（第 28–31 行）：`from paladin.models.cache import cache`、`from paladin.models.router`、`from paladin.models.watch`、`from paladin.adapters.deepseek`。它们是单行字符串里的 `\n` 转义，行级正则扫不到，`rewrite_imports.py` 不会改。建议改为 `paladin.orchestration.models.*` / `paladin.orchestration.adapters.deepseek`（不影响 CI，但 `paladin init` 生成的项目会 import 失败）。
2. **`paladin_adapter.py:12` 的“循环自导入”是误读**：该行在模块 docstring 的用法示例里（`from paladin_adapter import PaladinAdapter`），不是可执行 import。工具把它同步成 `from paladin.integrations.paladin_adapter import PaladinAdapter`，无运行影响，**不需要清理**。
3. **`reorganize_paladin.fixed.sh` 的搬移清单已过期**（按旧归属把 `experience_*` 全塞 `paladin/experience/`，且缺新增模块）。阶段 2 按本清单执行，不要直接跑该脚本；后续可同步或删除。
4. `paladin/__init__.py` 顶部仍保留原 `sys.path` shim（`_PALADIN_DIR` 插入）。import 全部改成绝对 `paladin.*` 后它可以清理，建议放下一版本；本次不动以降低风险。
5. `trinity_demo.py` 移入 `benchmarks/` 后独立运行需 `PYTHONPATH=.`（或已 editable 安装）。
6. `pyproject.toml` 已声明 `paladin = "paladin.cli:main"`；`cli.py` 内 `main()` 存在（行 59）。本地环境无 hatchling，`pip install -e .` 实际构建留给 CI 首次验证。

## 6. 回滚

```bash
git reset --hard <上一个提交>
# 禁止 git clean -fd：会连同未跟踪的新文件一起删掉
```
