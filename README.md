# Paladin — AI-Native Application Scaffolding

*零依赖脚手架 · 工具合成 · 沙箱验证* / *Zero-dependency scaffolding · Tool synthesis · Sandbox validation*

Paladin is the open-source engineering core behind [IXNO](https://ixno.com/) — a gene-pool powered AI orchestration framework. It treats the *model as a first-class citizen* and provides a scaffolding + validation toolchain for building robust AI agents.

Paladin 是 IXNO 基因池背后的开源工程内核。它把 *模型作为第一等公民*，为构建健壮的 AI Agent 提供脚手架 + 验证工具链。

## ✨ Features / 特性

| *English* | *中文* |
| --- | --- |
| Zero-dependency scaffolding (stdlib only) | 零依赖脚手架（仅标准库） |
| Tool synthesis via LLM codegen | 基于 LLM 代码生成的工具合成 |
| Sandboxed tool validation | 沙箱工具验证 |
| Multi-model adapters (DeepSeek / Ollama / Qwen) | 多模型适配器 |
| Entropy budget & metacognition gating | 熵预算与元认知门控 |
| Strategy marketplace & experience graph | 策略市场与经验图谱 |

## 🚀 Quick Start / 快速开始

### Installation / 安装

建议使用 Python 3.10 及以上版本：

```bash
git clone https://github.com/amyicf79/paladin-agent.git
cd paladin-agent
pip install -e .
```

### Configuration / 配置

模型密钥通过环境变量读取，请勿硬编码：

```bash
export DEEPSEEK_API_KEY="your-key-here"  # 可选，使用 DeepSeek 适配器时配置
# 或使用本地 Ollama
export OLLAMA_BASE_URL="http://localhost:11434"
```

也可以在 `paladin.toml` 中配置：

```toml
[models]
deepseek_api_key = ""  # 留空时默认从环境变量读取
```

### Minimal Usage / 最小用法

```python
from paladin import create_app

app = create_app()
# 注册工具、执行沙箱验证与编排调度
```

### CLI & Benchmark / 命令行与基准测试

```bash
paladin --help                                   # 查看可用命令
paladin init my_project                          # 创建脚手架项目
paladin migrate-experience <store_dir>           # 预览 v1 → Schema v2 经验迁移（默认 dry-run）
paladin migrate-experience <store_dir> --apply   # 备份 .v1.bak 后原地升级
python3 benchmarks/simulation_benchmark.py       # 运行仿真/基准测试，检查核心模块状态
```

### MCP Gate v2 / 门禁

`paladin/integrations/paladin_mcp_server.py` 是零依赖 stdio MCP server（JSON-RPC 2.0），
暴露 5 个门禁工具：`recall_experience`、`check_budget`、`verify_code`、`record_experience`、`report_outcome`。
经验胶囊默认存放在 `~/.paladin/capsules`（可用 `--store` 或 `PALADIN_CAPSULE_DIR` 覆盖）。

```json
{
  "mcpServers": {
    "paladin-gate": {
      "command": "python",
      "args": ["-m", "paladin.integrations.paladin_mcp_server", "--store", "~/.paladin/capsules"]
    }
  }
}
```

> 当前为 advisory 门禁：工具需要模型主动调用；`verify_code` 是 AST 静态安检而非隔离沙箱，
> `check_budget` 为 v2-lite 启发式。强制拦截（代理 / hook）与真实预算门控在后续阶段接入。

## 🧩 Architecture / 架构

paladin-agent 采用"核心运行时包 + 功能演进与评估脚本"的分层组织方式，核心关注工具生成安全化、模型调用可控化和历史经验可复用化。

### 核心模块划分

- **核心编排与模型适配**（`commander/`、`dispatcher/`、`models/`、`adapters/`）：负责任务拆解与分发、多模型后端（DeepSeek / Ollama / Qwen）统一接入，以及配置与运行时上下文管理。
- **工具合成、校验与自修复**（`codegen.py`、`validator.py`、`repair.py`、`loader.py`）：根据任务需求动态生成工具代码，经过静态/规则校验与零依赖加载；当校验未通过时，结合错误信息触发修复流程。
- **预算门控与自适应调度**（`entropy_budget.py`、`metacognition_gate.py`、`adaptive_epsilon.py`、`cascade_scheduler.py`）：控制推理与探索开销，在"尝试新策略/合成新工具"与"走稳妥既有路径"之间做动态权衡。
- **经验图谱、策略选择与评估**（`experience_graph.py`、`experience_store.py`、`experience_market.py`、`strategy_optimizer.py`、`reputation_tracker.py`、`simulation_benchmark.py`）：将过往执行经验与策略表现结构化沉淀，支持检索复用、效果评估与基准对比。
- **可观测性与外部接入**（`trace.py`、`audit_web.py`、`paladin_mcp_server.py`、`paladin_adapter.py`）：记录执行轨迹、提供审计入口，并支持对外暴露能力或接入上层业务系统。

### 关键数据流转

```text
用户任务 / 外部调用
       │
       ▼
门控与预算评估 (metacognition_gate / entropy_budget)
       │
       ├── 命中可用经验 / 策略 ──► 调度执行 (commander / dispatcher / adapters)
       │                                          │
       └── 缺少合适工具 ──► 工具合成与校验 (codegen ─► validator ─► repair ─► loader)
                                                  │
                                                  ▼
                                      轨迹记录与经验沉淀 (trace / experience_graph / store)
```

## 🤝 Ecosystem / 生态

- **IXNO Cloud** — the private gene pool API (search/push) that Paladin connects to. Register at ixno.com. / 私有基因池 API，Paladin 连接的数据层。
- **ixno-sdk (Python)** — thin client for the IXNO Cloud API. / IXNO 云端 API 的 Python 轻客户端。
- **ixno-sdk-ts (TypeScript)** — same client for the TS ecosystem.

## 📄 License / 许可

See LICENSE.

---

Paladin · AI-Native Scaffolding · model as first-class citizen
