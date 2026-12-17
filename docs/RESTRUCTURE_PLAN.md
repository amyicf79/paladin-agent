# paladin-agent 目录重组方案（定稿 · 2026-12-17 归属拍板）

> 状态：方案定稿 + 实施前风险审查（已按代码核对归属）
> 核心原则：根目录只留「入口、配置和说明文档」，业务代码收敛进规范的包目录；通过 re-export shim 保证原有 import 路径不立刻报错。
> 归属拍板：以根目录 `__init__.py` 的公开导出为准——被 `from paladin.X import` 声明在顶层的模块留在 `paladin/` 顶层，保住公开 API 契约；其余按职责分层。

---

## 一、重组后的目标目录结构

```text
paladin-agent/
├── paladin/                          # 核心运行时包（所有稳定主干代码收敛于此）
│   ├── __init__.py                   # 相对导入，公开导出 Paladin / SemanticSearch / ExperienceGraph / ExperienceStore / StrategyOptimizer
│   ├── app.py                        # 应用入口与生命周期
│   ├── cli.py                        # 命令行入口
│   ├── config.py                     # 配置加载
│   ├── semantic_search.py            # 语义检索引擎（公开导出，留顶层）
│   ├── experience_graph.py           # 经验图谱（公开导出，留顶层）
│   ├── experience_store.py           # 经验存储（公开导出，留顶层）
│   ├── strategy_optimizer.py         # 策略优化（公开导出，留顶层）
│   ├── core/                         # 工具合成、校验、自修复与加载闭环
│   │   ├── codegen.py
│   │   ├── validator.py
│   │   ├── repair.py
│   │   ├── loader.py
│   │   └── trace.py
│   ├── orchestration/                # 任务编排、分发、模型与 Agent 协作
│   │   ├── commander/
│   │   ├── dispatcher/
│   │   ├── models/
│   │   ├── adapters/
│   │   ├── agent_bid.py
│   │   ├── agent_registry.py
│   │   ├── market_scheduler.py
│   │   └── multi_agent_arbiter.py
│   ├── gating/                       # 预算门控、治理与质量闸门
│   │   ├── entropy_budget.py
│   │   ├── metacognition_gate.py
│   │   ├── adaptive_epsilon.py
│   │   ├── cascade_scheduler.py
│   │   ├── adaptive_governance.py
│   │   ├── env_classifier.py
│   │   └── quality_gate.py
│   ├── experience/                   # 经验市场、策略评估与认知分区
│   │   ├── experience_market.py
│   │   ├── strategy_similarity.py
│   │   ├── reputation_tracker.py
│   │   ├── cognitive_zone.py
│   │   ├── dual_path.py
│   │   └── strategy_registry.py
│   └── integrations/                 # 外部协议、适配与执行钩子
│       ├── paladin_mcp_server.py
│       ├── paladin_adapter.py
│       ├── audit_web.py
│       ├── openworker_executor.py
│       └── trinity_bus.py
├── benchmarks/                       # 基准测试与演示脚本（与运行时解耦）
│   ├── simulation_benchmark.py
│   └── trinity_demo.py
├── migration-kit/                    # 迁移工具、审查报告与 smoke tests（现状）
│   └── tests/
│       ├── conftest.py
│       ├── test_validator.py
│       ├── test_repair.py
│       └── test_experience_store.py
├── docs/                             # 文档与历史发版归档
│   ├── architecture.md
│   ├── RESTRUCTURE_PLAN.md
│   ├── STAGE2_CHECKLIST.md
│   └── releases/                     # 原根目录 RELEASE_v*.md / RELEASE_v*.json
├── .github/workflows/ci.yml
├── pyproject.toml
├── README.md
└── LICENSE
```

**归属定稿（2026-12-17）**：`app`、`semantic_search`、`experience_graph`、`experience_store`、`strategy_optimizer`、`cli`、`config` 留 `paladin/` 顶层（保住 `from paladin.experience_store import ExperienceStore` 等公开 API 契约）；其余按职责分层。

**模块总数按代码核对为 40 个**（36 个根 `.py` 去掉 `__init__.py` + 4 个子包目录 `commander`/`dispatcher`/`models`/`adapters`）。此前口头说的 38 个少算 2 个，以本表 40 为准。

## 二、根目录文件归类迁移对照表（40 模块）

| 原位置 | 目标位置 | 迁移说明 |
| --- | --- | --- |
| `__init__.py` | `paladin/__init__.py` | 改为相对导入 `from .X import`，保留公开导出 |
| `app.py`、`cli.py`、`config.py`、`semantic_search.py`、`experience_graph.py`、`experience_store.py`、`strategy_optimizer.py` | `paladin/`（顶层） | 入口 + 公开 API 导出层（以 `__init__.py` 声明为准） |
| `codegen.py`、`validator.py`、`repair.py`、`loader.py`、`trace.py` | `paladin/core/` | 工具合成与沙箱校验主链路 |
| `commander/`、`dispatcher/`、`models/`、`adapters/` | `paladin/orchestration/` | 核心编排与多模型适配层 |
| `agent_bid.py`、`agent_registry.py`、`market_scheduler.py`、`multi_agent_arbiter.py` | `paladin/orchestration/` | Agent 协作、调度与仲裁 |
| `entropy_budget.py`、`metacognition_gate.py`、`adaptive_epsilon.py`、`cascade_scheduler.py`、`adaptive_governance.py`、`env_classifier.py`、`quality_gate.py` | `paladin/gating/` | 预算门控、治理、环境分类与质量闸门 |
| `experience_market.py`、`strategy_similarity.py`、`reputation_tracker.py`、`cognitive_zone.py`、`dual_path.py`、`strategy_registry.py` | `paladin/experience/` | 经验市场、策略评估与认知分区 |
| `paladin_mcp_server.py`、`paladin_adapter.py`、`audit_web.py`、`openworker_executor.py`、`trinity_bus.py` | `paladin/integrations/` | 对外 MCP / 适配 / 审计 / 执行钩子 |
| `simulation_benchmark.py`、`trinity_demo.py` | `benchmarks/` | 与生产运行时解耦，便于独立运行 |
| `RELEASE_v1.1.0.md` … `RELEASE_v3.0.0.json` | `docs/releases/` | 清空根目录的历史发版碎片 |

## 三、兼容性策略（不炸掉现有调用）

### 1. `paladin/__init__.py` 保留顶级导出（已按此改）

```python
from .app import Paladin
from .semantic_search import SemanticSearch, semantic_search, get_engine
from .experience_graph import ExperienceGraph, get_graph, rebuild_graph
from .experience_store import ExperienceStore, Experience
from .strategy_optimizer import StrategyOptimizer
```

`from paladin import ExperienceStore` 等旧公开入口继续可用；内部 import 先统一改成绝对路径 `paladin.*`，不再依赖顶层裸名。

### 2. 旧路径留极简转发垫片（过渡 1–2 个版本，可选）

若仍有脚本直接 `import validator` 或 `python3 simulation_benchmark.py`，可在旧位置放只含转发逻辑的短文件并加废弃提示（修正版迁移脚本的 `--with-shims` 参数，默认关闭）：

```python
# 原 validator.py（过渡期兼容垫片）
import sys as _sys
import warnings as _warnings

_warnings.warn(
    "Importing 'validator' directly is deprecated; use 'paladin.core.validator'.",
    DeprecationWarning,
    stacklevel=2,
)
import paladin.core.validator as _target  # noqa: E402

_sys.modules[__name__] = _target   # 符号无损、副作用只执行一次
```

### 3. 更新入口配置

`pyproject.toml` 的 CLI entry point 保持 `paladin = "paladin.cli:main"`，为新包布局补充 hatchling 打包配置并在落地后跑一次 `pip install -e .` 验证。

### 4. 三类 import 路径 + 字符串动态路径必须改写（`rewrite_imports.py` 已覆盖）

| 形式 | 例子 | 改写后 |
| --- | --- | --- |
| 顶层裸导入 | `from semantic_search import ...` / `import validator` | `from paladin.semantic_search import ...` / `from paladin.core import validator` |
| 相对导入（跨目录） | `from ..codegen import CodeGenerator` | `from paladin.core.codegen import CodeGenerator` |
| 已带 `paladin.` 前缀的旧路径 | `from paladin.models.cache import cache` | `from paladin.orchestration.models.cache import cache` |
| 字符串动态路径 | `"paladin.adapters.deepseek.DeepSeekAdapter"` | `"paladin.orchestration.adapters.deepseek.DeepSeekAdapter"` |

同包相对导入（`from .base import`、`from .protocol import`、`from .planner import`）随包整体搬迁，保持不动。`rewrite_imports.py` 的 ROOT 会向上找到仓库根（`paladin/` 或 `validator.py` 所在目录）；实测在本次源码上 dry-run 为 **94 处替换 / 20 个文件**。

## 四、建议的迁移顺序

| 提交 | 内容 | 风险 |
| --- | --- | --- |
| 第 1 次 | 把 `RELEASE_v*.md` / `.json` 移进 `docs/releases/`，根目录立刻清爽一半 | 零风险 |
| 第 2 次 | 把 `simulation_benchmark.py` / `trinity_demo.py` 移进 `benchmarks/`，更新 README 中的运行命令 | 低风险 |
| 第 3 次 | 创建 `paladin/` 子包结构，迁移 40 个模块（含 `__init__.py` → `paladin/__init__.py`），跑 `rewrite_imports.py --apply` 改 import，保留兼容垫片（可选） | 核心重构 |
| 第 4 次 | 更新 `pyproject.toml` 打包配置并验证 `pip install -e .`；CI 的 smoke test 从 gated skip 变成真跑 8 个测试全绿 | 收尾 |

详细可执行命令见 `docs/STAGE2_CHECKLIST.md`。

---

## 五、实施前风险审查（待确认后才能动手）

方案的分层方向是对的：主干收敛、软迁移、分批提交，每一步都可回滚。但「兼容垫片」本身有几处会埋雷，属于必须先想清楚的根因问题，不是补丁能盖住的。

### R1. `import *` 会静默丢符号

`from paladin.core.validator import *` 的转发范围取决于 `__all__`。若原模块没有 `__all__`，只转发不以下划线开头的名字 —— `from validator import _helper` 这类调用在垫片下直接 `ImportError`。**处理**：垫片显式列出导出符号，或在新模块补齐 `__all__` 后逐项核对。

### R2. 模块级副作用会被执行两次

`experience/` 下的模块若有模块级注册（装饰器、`register_strategy()` 之类），旧垫片与新路径各 import 一次 = 注册两次。过渡期内行为已经不一致，而且很难排查。**处理**：先审计所有模块级副作用，改成幂等注册；垫片改为「明确报错并指向新路径」而非静默转发，逼迫调用方迁移。

### R3. `__init__.py` 顶层导入引发循环依赖与开销

`from .app import ...` 会把整个应用依赖树拉进每次 `import paladin`。若 orchestration 里的模块反过来 `import paladin` 取常量/配置，就是循环导入。**处理**：用 PEP 562 的 `__getattr__` 做懒加载，把重导出推迟到真正访问时。

### R4. `benchmarks/` 独立运行的 `sys.path` 陷阱

`python3 benchmarks/simulation_benchmark.py` 时 `sys.path[0]` 是 `benchmarks/`，仓库根不在路径里。脚本内 `from paladin import ...` 只有在已 `pip install -e .` 时才成立。**处理**：README 里把安装步骤放在 benchmark 之前，或脚本开头显式把仓库根插入 `sys.path`。

### R5. 测试放最后 = 裸奔重构

原方案把 `tests/` 和 CI 放在第 4 次提交，意味着前 3 次动核心代码时没有测试网。`import` 路径断裂、循环依赖这类问题恰恰在重构中途出现。**处理**：把顺序调整为「第 0 次提交先加 smoke test（覆盖 import 路径、CLI 入口、核心链路）」，之后每次提交都跑一遍。与「影子先行 / 先验证后上线」的纪律一致。

### R6. 用 `git mv` 而非直接移动

直接移动 + 新建会让 `git blame` 断裂。迁移全程用 `git mv` 保留文件历史。

### R7. 文档链接断裂

`RELEASE_v*.md` 移进 `docs/releases/` 后，README / CHANGELOG 里的相对链接会断。第 1 次提交时全局 grep 所有引用并同步更新。

### R8. 打包配置误识别

若有 `pyproject.toml` 且 setuptools 用自动发现，新增 `paladin/` 后可能被识别成多个顶层包（散落在根目录的 `.py` 也会被收进去）。**处理**：显式声明 `[tool.hatch.build.targets.wheel] packages = ["paladin"]`，改完 `pip install -e .` 后验证 `paladin` 命令指向新入口。

---

## 六、结论

方案分层合理、迁移顺序可回滚，方向认可。但**不要直接按第四次提交的顺序动手**：先把 smoke test 提前到第一步（R5），把垫片从「静默转发」改成「显式废弃 + 幂等注册审计」（R1/R2），把重导出改为懒加载（R3）。这三点处理干净，剩下的就是常规搬移；处理不干净，垫片会从「过渡保险」变成「长期暗雷」。

---

## 七、2026-12-17 复核记录

- 归属拍板：以 `__init__.py` 公开声明为准，5 个公开导出模块留 `paladin/` 顶层；`experience_*` 不再统一塞进 `paladin/experience/`（旧方案的三处偏差在此更正）。
- 模块数核对：40 个（36 个根 `.py` + 4 个子包），映射表全量覆盖，无遗漏。
- 工具修复：`rewrite_imports.py` 的 ROOT 上溯、head 丢失、相对导入、已带 `paladin.` 前缀的旧路径、字符串动态路径（`adapters/__init__.py` 的 `_registry`）。
- 实测 dry-run：94 处替换 / 20 文件；静态对账 27 个改写目标全部可定位、零悬空；模拟重组 + `--apply` 后 pytest 8 passed、`import paladin` 正常导出。
- 已知遗留：① `cli.py` 的 `_TEMPLATE` 字符串里仍有 `paladin.models.*` / `paladin.adapters.deepseek`（单行 `\n` 转义，行正则扫不到），需手工改；② `paladin_adapter.py:12` 是 docstring 用法示例（不是真 import，无循环自导入问题）；③ `reorganize_paladin.fixed.sh` 的搬移清单基于旧归属，阶段 2 请按 `docs/STAGE2_CHECKLIST.md` 执行。
