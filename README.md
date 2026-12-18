# Paladin — AI 的门禁 · MCP Gate

[![CI](https://github.com/amyicf79/paladin-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/amyicf79/paladin-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![License](https://img.shields.io/badge/license-Apache_2.0-lightgrey)

**Zero-dependency MCP gate for AI coding agents: AST safety check, budget circuit-breaker, and cross-agent experience capsules.**

Paladin 不是又一个 Agent，而是挂在 Claude Code / Cursor 等编码 Agent 前面的**零依赖门禁**（stdio MCP Server，JSON-RPC 2.0）：
落在经验库里的是**经验胶囊（Schema v2）**，必须经另一个 Agent 独立复现才会从隔离区晋升为可用；生成的代码先过 AST 静态安检，重试前先过预算熔断。

> 零第三方依赖（纯标准库）· Python ≥ 3.10 · Apache-2.0 · 230 passed pytest

## ⚡ 30 秒接入

```bash
git clone https://github.com/amyicf79/paladin-agent.git
cd paladin-agent
pip install -e .
```

在 MCP 客户端（Claude Code / Cursor 等）配置里加上：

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

经验胶囊默认存放在 `~/.paladin/capsules`（可用 `--store` 或 `PALADIN_CAPSULE_DIR` 覆盖）。

### PreToolUse 硬门禁（可选，执行前拦截）

MCP 工具需要模型主动调用；挂上宿主 Hook 后，Write / Edit / MultiEdit / Bash 执行前会被强制过一遍 AST 安检，
`exit 2` 硬拦截并把违规原因反馈给 Agent，`exit 0` 放行。在 Claude Code 的 `.claude/settings.json` 中挂载：

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Write|Edit|MultiEdit|Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python -m paladin.integrations.paladin_hook --store ~/.paladin/capsules",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

- 内部错误（坏 JSON / 扫描器崩溃）默认 **Fail-Open**（exit 0 + stderr 警告）；加 `--strict` 或设 `PALADIN_HOOK_STRICT=1` 切 **Fail-Closed**（exit 2）。
- 覆盖范围：`.py` 的 Write 全文、Edit / MultiEdit 还原完整文件后扫描（文件缺失时退回片段扫描 + 高危模式兜底）、Bash 内的 `python -c` 与 `python - <<EOF`。
- 未覆盖：shell 重定向写 `.py`、非 `.py` 文件、pip/npm 等命令；已按 Claude Code PreToolUse 的 stdin JSON / exit-code 契约实现，其它宿主需按其 Hook 协议加薄适配。

## 🛡 门禁闭环（5 个 MCP Tools）

`recall_experience → check_budget → verify_code → record_experience → report_outcome`

| 工具 | 何时调 | 关键出参 |
|---|---|---|
| `recall_experience` | 遇错 / 复杂任务开局 | `matched`, `exact_env_match`, `capsules[]`, `recommendation` |
| `check_budget` | 重试前 / 调贵模型前 | `decision`, `reason`, `entropy_score`, `suggested_model_tier`, `max_retries_left`, `store_health`, `metacognition` |
| `verify_code` | 执行生成代码前 | `passed`, `sandbox_policy_passed`, `violations[]`, `evidence{}`；违规含 AST 危险调用与 `undefined_reference`（模块/符号不存在，防编造 API） |
| `record_experience` | 解决新问题且验证通过后 | `capsule_id`, `status`, `initial_reputation`, `env_fingerprint` |
| `report_outcome` | 采纳胶囊后（无论成败） | `previous_status`, `new_status`, `new_reputation_score`, `action_taken` |

### 为什么可信：Schema v2 经验胶囊

- **默认隔离**：新记录 `status=quarantine`、`reputation=0.5`，不会直接进入推荐。
- **跨 Agent 独立复现才晋升**：`report_outcome` 必须带 `agent`；由另一 Agent 复现成功才转 `active`。
- **自带复现证据无效**：`record_experience` 强制清零 `evidence.reproduction_count/reproduced_by`。
- **失败会中毒**：成功 `+0.12*(1-score)`，失败 `-0.22*score-0.05`；连续 2 次失败或分数 < 0.25 → `poisoned`。
- **双读单写**：v1 存量文件读取时投影为 v2 视图（不主动改盘）；新写入默认落 v2（`cap_*.json`），
  设 `PALADIN_WRITE_SCHEMA=v1` 可秒级回退旧格式。
- **AST 安检**：别名追踪（`import os as o` / `from os import system`）与 `getattr` 绕过都会被拦截。

> 两种交付模式：**advisory MCP 门禁**（模型主动调用 5 个工具）与 **PreToolUse 硬门禁**（宿主在工具执行前强制拦截，见上）。
> `verify_code` 是 AST 静态安检而非隔离沙箱；除危险调用外还做**存在性核验**：导入的模块 / 符号在当前项目或环境中不存在会以 `undefined_reference` 拦下（防 Agent 编造 API / 路径；可用 `policy.check_references=false` 关闭），`check_budget` 由确定性预算/循环规则 + 真实 `MetacognitionGate`（可选 `task_signature`）与 `EntropyBudget` 库健康信号驱动，核心模块异常时自动回退纯启发式。
> Hook 第一版仅覆盖 `.py` 写入/编辑与 Bash 内联 Python，未覆盖的绕过路径见上；默认 Fail-Open，可切 Fail-Closed。

## 🧪 验证与命令行

```bash
# 测试（在 migration-kit 目录下运行）
cd migration-kit && python -m pytest -q          # 230 passed

# CLI
paladin --help
paladin init my_project                          # 创建脚手架项目
paladin run "给这个仓库加个健康检查接口" --mock      # 执行自然语言任务（mock 后端）
paladin migrate-experience <store_dir>           # 预览 v1 → Schema v2 迁移（默认 dry-run）
paladin migrate-experience <store_dir> --apply   # 备份 .v1.bak 后原地升级
paladin seed-examples --store ~/.paladin/capsules # 写入 4 条防幻觉种子胶囊（幂等）
python3 benchmarks/simulation_benchmark.py       # 仿真 / 基准测试
```

## 🧩 Architecture / 架构

核心运行时包 `paladin/`（40 模块）+ 功能演进与评估脚本。关注工具生成安全化、模型调用可控化、历史经验可复用化。

- **核心编排与模型适配**（`commander/`、`dispatcher/`、`models/`、`adapters/`）：任务拆解与分发、多模型后端（DeepSeek / Ollama / Qwen）统一接入。
- **工具合成、校验与自修复**（`codegen.py`、`validator.py`、`repair.py`、`loader.py`）：动态生成工具代码，静态/规则校验与零依赖加载，失败触发修复。
- **预算门控与自适应调度**（`gating/entropy_budget.py`、`gating/metacognition_gate.py`、`gating/budget_bridge.py`、`adaptive_epsilon.py`、`cascade_scheduler.py`）：控制推理与探索开销。
- **经验图谱、策略选择与评估**（`experience/`、`experience_store.py`、`experience_graph.py`、`experience_market.py`、`strategy_optimizer.py`、`reputation_tracker.py`）：经验胶囊沉淀、检索复用、效果评估。
- **可观测性与外部接入**（`trace.py`、`audit_web.py`、`integrations/paladin_mcp_server.py`、`integrations/paladin_hook.py`、`integrations/paladin_adapter.py`）：轨迹审计、MCP 门禁、PreToolUse 硬拦截、对外接入。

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

### 通用防幻觉 Skill（随仓库分发）

MCP 是 advisory，模型不一定会主动调 `verify_code`。`skills/paladin-anti-hallucination/`（v2）把纪律从「Python 代码」推广到**任意 AI 断言**：路径、符号、CLI 子命令、配置项、数值、事实——先出示证据，再下断言。入口是 `paladin.verification.claim.verify_claim`（三态 `verified / unverified / blocked`，只认明确反证，缺证据一律留白不拦），契约见 [docs/VERIFY_CLAIM_CONTRACT.md](docs/VERIFY_CLAIM_CONTRACT.md)。内置 `python_ast`、`repo_grep`、`source_grounding` 三个适配器，可插拔扩展；`verify_imports.py` 仍是零依赖兜底：

- **三条铁律**：无证据不写存在性断言；落盘 `.py` 前必须过 `verify_code` 或脚本；结论区分「已验证（附证据）」与「未核实（推断）」。
- **脚本 `scripts/verify_imports.py`**：与 `verify_code` 的 `undefined_reference` 同源规则，报错附最近邻建议
  （`(did you mean: 'paladin.gating.entropy_budget'?)` / `(did you mean: 'ExperienceCapsule'?)`）。
  退出码 `0` 通过 / `1` 违规 / `2` 用法错误；支持文件或 stdin、`--root`、`--json`。
- **安装**：把 `skills/paladin-anti-hallucination/` 放到 `~/.workbuddy/skills/`（用户级），WorkBuddy 目录即可发现。
- **同源回归**：`test_anti_hallucination_skill_regression.py` 用真实幻觉样本对比仓库副本与 `verify_code` 的判定和违规文本，双实现漂移即失败；同时锁定三类静态盲区（属性级 / CLI 子命令 / 星号导入）与 `0/1/2` 退出码。
- **核验轨迹（执行循环内嵌监控）**：`verify_code` 与 `verify_imports.py` 每次核验追加一条到
  `~/.paladin/verify-trace.jsonl`（`PALADIN_VERIFY_TRACE` 可改路径）；三态 `verified/unverified/blocked`，
  `fix_state` 自动识别「修正后重验」。写盘旁路、失败不影响判定。`paladin verify-log --last 20` 回看
  （`--json` 机器可读）。WorkBuddy 无工具级 hook，「实时」靠 Skill 的「落盘即验、验后即记」节拍实现。
- **事实核验与证据卡（判决 → 证据）**：`source_grounded` 适配器判断断言的数字/日期是否被给定来源支撑——
  判 grounding 不判真伪，缺来源一律留白；裸 `fact` 仍无适配器（交证据是硬约束）。
  `evidence_card.render()` 把结果渲染成带来源/时间/边界的可注入上下文文本块——**判决可忽略，证据必须面对**。
  CLI：`paladin verify-fact --text "..." --source "..." [--source-ref --as-of]`（`--json`，证伪退出码 1）。
- **检索增强核验（接腾讯文档）**：`research_claim(text, retriever)` 把「取来源」与「核验来源」解耦——
  核心库零依赖、只认检索器协议（`retriever(query, limit) -> sources`），检索不到/异常一律 `unverified`，绝不伪造。
  腾讯文档取数在 WorkBuddy 侧桥接脚本 `skills/paladin-anti-hallucination/scripts/tdoc_sources.py`
  （调 `manage.search_file` + `get_content`，票据由宿主注入、参数须先 `tdoc_schema` 查过再传，不内嵌猜测）；
  输出直接喂给 `paladin verify-research --text "..." --sources-json '<json>'` 出证据卡。
  CI 用假检索器验证整条编排，不需要票据；未授权时桥接脚本输出 `sources: []` 并说明原因，不阻塞。

```bash
python skills/paladin-anti-hallucination/scripts/verify_imports.py path/to/file.py --root .
printf 'from paladin.entropy_budget import EntropyBudget\n' \
  | python skills/paladin-anti-hallucination/scripts/verify_imports.py - --root .
paladin verify-log --last 20          # 回看这轮验了几次、抓到几次、哪些是修正后重验
paladin verify-research --text "公司成立于 1999 年" \
  --sources-json '{"sources":[{"text":"公司成立于 1999 年。","ref":"tdoc://A1"}]}'
```

## 📚 文档

- [docs/V2_MCP_AND_MIGRATION.md](docs/V2_MCP_AND_MIGRATION.md) — v2 门禁契约、Schema v2 胶囊、v1 迁移与投影层
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 模块分层与数据流
- [docs/ECOSYSTEM.md](docs/ECOSYSTEM.md) — 生态与接入
- [llms.txt](llms.txt) — 给 AI 编码工具/搜索引擎的纯文本索引

## 🤝 Ecosystem / 生态

- **IXNO Cloud** — the private gene pool API (search/push) that Paladin connects to. Register at ixno.com. / 私有基因池 API。
- **ixno-sdk (Python)** — thin client for the IXNO Cloud API.
- **ixno-sdk-ts (TypeScript)** — same client for the TS ecosystem.

## 📄 License / 许可

Apache License 2.0，见 [LICENSE](LICENSE)。

---

Paladin · AI 的门禁 · MCP Gate · model as first-class citizen
