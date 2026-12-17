# paladin-agent 目录重组方案（草案 · 待评审）

> 状态：方案存档 + 实施前风险审查
> 核心原则：根目录只留「入口、配置和说明文档」，业务代码收敛进规范包目录；通过 re-export shim 保证原有 import 路径不立刻报错。

---

## 一、重组后的目标目录结构

```text
paladin-agent/
├── paladin/                      # 核心运行时包（所有稳定主干代码收敛于此）
│   ├── __init__.py               # 统一对外暴露 create_app 等核心 API
│   ├── app.py                    # 应用入口与生命周期
│   ├── cli.py                    # 命令行入口
│   ├── core/                     # 工具合成、校验、自修复与加载闭环
│   │   ├── codegen.py
│   │   ├── validator.py
│   │   ├── repair.py
│   │   ├── loader.py
│   │   └── trace.py
│   ├── orchestration/            # 任务编排、分发与模型层
│   │   ├── commander/            # 原 commander/
│   │   ├── dispatcher/           # 原 dispatcher/
│   │   ├── models/               # 原 models/
│   │   └── adapters/             # 原 adapters/
│   ├── gating/                   # 预算门控与自适应调度
│   │   ├── entropy_budget.py
│   │   ├── metacognition_gate.py
│   │   ├── adaptive_epsilon.py
│   │   └── cascade_scheduler.py
│   ├── experience/               # 经验图谱、存储、策略优化与信誉评估
│   │   ├── experience_graph.py
│   │   ├── experience_store.py
│   │   ├── experience_market.py
│   │   ├── strategy_optimizer.py
│   │   ├── strategy_similarity.py
│   │   └── reputation_tracker.py
│   └── integrations/             # 外部协议与审计入口
│       ├── paladin_mcp_server.py
│       ├── paladin_adapter.py
│       └── audit_web.py
├── benchmarks/                   # 基准测试与仿真实验
│   └── simulation_benchmark.py
├── tests/                        # 自动化单元测试（后续补齐）
├── docs/                         # 文档与历史发版归档
│   ├── architecture.md
│   └── releases/                 # 原根目录 RELEASE_v*.md / RELEASE_v*.json
├── paladin.toml                  # 示例/默认配置
├── pyproject.toml                # 打包与依赖配置（若有）
├── README.md
├── CONTRIBUTING.md               # 建议新增
└── LICENSE
```

## 二、根目录文件归类迁移对照表

| 原位置 | 目标位置 | 迁移说明 |
| --- | --- | --- |
| `app.py`、`cli.py` | `paladin/` | 保持作为包级主入口 |
| `codegen.py`、`validator.py`、`repair.py`、`loader.py`、`trace.py` | `paladin/core/` | 工具合成与沙箱校验主链路 |
| `commander/`、`dispatcher/`、`models/`、`adapters/` | `paladin/orchestration/` | 核心编排与多模型适配层 |
| `entropy_budget.py`、`metacognition_gate.py`、`adaptive_epsilon.py`、`cascade_scheduler.py` | `paladin/gating/` | 预算门控与调度策略 |
| `experience_*.py`、`strategy_*.py`、`reputation_tracker.py` | `paladin/experience/` | 经验图谱、市场与策略评估 |
| `paladin_mcp_server.py`、`paladin_adapter.py`、`audit_web.py` | `paladin/integrations/` | 对外 MCP / 适配 / 审计 Web 入口 |
| `simulation_benchmark.py` | `benchmarks/` | 与生产运行时解耦，便于独立运行 |
| `RELEASE_v1.1.0.md` … `RELEASE_v3.0.0.json` | `docs/releases/` | 清空根目录的历史发版碎片 |

## 三、兼容性策略（不炸掉现有调用）

### 1. 在 `paladin/__init__.py` 保留顶级导出

历史代码若写 `from paladin import create_app`，直接在 `__init__.py` 里从新路径转发：

```python
from .app import create_app

__all__ = ["create_app"]
```

### 2. 旧路径留极简转发垫片（过渡 1–2 个版本）

若仍有脚本直接 `import validator` 或 `python3 simulation_benchmark.py`，可在旧位置放只含转发逻辑的短文件并加废弃提示：

```python
# 原 validator.py（过渡期兼容垫片）
import warnings

warnings.warn(
    "Importing 'validator' directly is deprecated; "
    "use 'paladin.core.validator'.",
    DeprecationWarning,
    stacklevel=2,
)

from paladin.core.validator import *  # noqa: F401,F403
```

### 3. 更新入口配置

若有 `pyproject.toml`，把 CLI entry point 指向新路径（例如 `paladin = "paladin.cli:main"`），改完跑一次 `pip install -e .` 确认命令仍可用。

## 四、建议的迁移顺序

| 提交 | 内容 | 风险 |
| --- | --- | --- |
| 第 1 次 | 把 `RELEASE_v*.md` / `.json` 移进 `docs/releases/`，根目录立刻清爽一半 | 零风险 |
| 第 2 次 | 把 `simulation_benchmark.py` 移进 `benchmarks/`，更新 README 中的运行命令 | 低风险 |
| 第 3 次 | 创建 `paladin/` 子包结构，迁移 `.py` 文件和原文件夹，同步修正内部相对导入并保留兼容垫片 | 核心重构 |
| 第 4 次 | 补上 `tests/` 和 CI 验证所有导入与核心链路，确认无误后在下一大版本移除旧垫片 | 收尾 |

---

## 五、实施前风险审查（待确认后才能动手）

方案的分层方向是对的：主干收敛、软迁移、分批提交，每一步都可回滚。但「兼容垫片」本身有几处会埋雷，属于必须先想清楚的根因问题，不是补丁能盖住的。

### R1. `import *` 会静默丢符号

`from paladin.core.validator import *` 的转发范围取决于 `__all__`。若原模块没有 `__all__`，只转发不以下划线开头的名字 —— `from validator import _helper` 这类调用在垫片下直接 `ImportError`。**处理**：垫片显式列出导出符号，或在新模块补齐 `__all__` 后逐项核对。

### R2. 模块级副作用会被执行两次

`experience/` 下的模块若有模块级注册（装饰器、`register_strategy()` 之类），旧垫片与新路径各 import 一次 = 注册两次。过渡期内行为已经不一致，而且很难排查。**处理**：先审计所有模块级副作用，改成幂等注册；垫片改为「明确报错并指向新路径」而非静默转发，逼迫调用方迁移。

### R3. `__init__.py` 顶层导入引发循环依赖与开销

`from .app import create_app` 会把整个应用依赖树拉进每次 `import paladin`。若 orchestration 里的模块反过来 `import paladin` 取常量/配置，就是循环导入。**处理**：用 PEP 562 的 `__getattr__` 做懒加载，把 `create_app` 的实例化推迟到真正调用时。

### R4. `benchmarks/` 独立运行的 `sys.path` 陷阱

`python3 benchmarks/simulation_benchmark.py` 时 `sys.path[0]` 是 `benchmarks/`，仓库根不在路径里。脚本内 `from paladin import ...` 只有在已 `pip install -e .` 时才成立。**处理**：README 里把安装步骤放在 benchmark 之前，或脚本开头显式把仓库根插入 `sys.path`。

### R5. 测试放最后 = 裸奔重构

原方案把 `tests/` 和 CI 放在第 4 次提交，意味着前 3 次动核心代码时没有测试网。`import` 路径断裂、循环依赖这类问题恰恰在重构中途出现。**处理**：把顺序调整为「第 0 次提交先加 smoke test（覆盖 import 路径、CLI 入口、核心链路）」，之后每次提交都跑一遍。与「影子先行 / 先验证后上线」的纪律一致。

### R6. 用 `git mv` 而非直接移动

直接移动 + 新建会让 `git blame` 断裂。迁移全程用 `git mv` 保留文件历史。

### R7. 文档链接断裂

`RELEASE_v*.md` 移进 `docs/releases/` 后，README / CHANGELOG 里的相对链接会断。第 1 次提交时全局 grep 所有引用并同步更新。

### R8. 打包配置误识别

若有 `pyproject.toml` 且 setuptools 用自动发现，新增 `paladin/` 后可能被识别成多个顶层包（散落在根目录的 `.py` 也会被收进去）。**处理**：显式声明 `packages = ["paladin"]`，改完 `pip install -e .` 后验证 `paladin` 命令指向新入口。

---

## 六、结论

方案分层合理、迁移顺序可回滚，方向认可。但**不要直接按第四次提交的顺序动手**：先把 smoke test 提前到第一步（R5），把垫片从「静默转发」改成「显式废弃 + 幂等注册审计」（R1/R2），把 `create_app` 改为懒加载（R3）。这三点处理干净，剩下的就是常规搬移；处理不干净，垫片会从「过渡保险」变成「长期暗雷」。
