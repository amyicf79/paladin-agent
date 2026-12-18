# Paladin v2 — MCP Tools 契约与 v1→v2 迁移方案（核对版）

> 已落位到仓库 `amyicf79/paladin-agent`：
> `paladin/experience/capsule.py`、`store.py`、`migration.py`、`mcp_tools.py`，
> 以及 `paladin/integrations/paladin_mcp_server.py`（stdio JSON-RPC 2.0 门禁 server，替换旧 v0.1）；
> 离线迁移命令并入 `paladin migrate-experience <store_dir> [--apply]`。
> 测试：`paladin-agent-repo/migration-kit/tests/` 共 **230 passed**（Python 3.12 / pytest，零第三方依赖）。

---

## 一、5 个核心 MCP Tools

闭环：`recall_experience → check_budget → verify_code → record_experience → report_outcome`

| 工具 | 何时调 | 必填入参 | 关键出参 |
|---|---|---|---|
| `recall_experience` | 遇错 / 复杂任务开局 | `query`, `env{os_name, python_version}` | `matched`, `exact_env_match`, `capsules[]`, `recommendation` |
| `check_budget` | 重试前 / 调贵模型前 | `task_id`, `action_type`, `attempt_count`（可选 `task_signature`, `risk_level`, `estimated_tokens`, `actual_tokens`, `remaining_budget_tokens`） | `decision`, `reason`, `entropy_score`, `suggested_model_tier`, `max_retries_left`, `budget_left_tokens`, `budget_source`, `accounting{}`, `store_health`, `metacognition`（传 `task_signature` 时） |
| `verify_code` | 执行生成代码前 | `code` 或 `file_path` | `passed`, `sandbox_policy_passed`, `violations[]`（含 `undefined_reference` 存在性核验）, `evidence{}` |
| `record_experience` | 解决新问题且验证通过后 | `trigger_pattern`, `solution_summary`, `solution_steps`, `env`, `source_agent` | `capsule_id`, `status`, `initial_reputation`, `env_fingerprint` |
| `report_outcome` | 采纳胶囊后（无论成败） | `capsule_id`, `outcome`, `agent` | `previous_status`, `new_status`, `new_reputation_score`, `action_taken` |

### 相对草案的 5 处修正

1. **`report_outcome` 增加必填 `agent`**（草案漏了）。状态机晋升条件是「**跨 Agent** 独立复现」，没有 agent 就永远停在 QUARANTINE。
2. **`record_experience` 强制清零 `evidence.reproduction_count/reproduced_by`**。写入方不能自带"我复现过了"；复现证据只能由另一 Agent 的 `report_outcome` 产生。
3. **`check_budget` 按 `task_id` 累积历史签名**（原草案缺状态载体）。`repeats` 语义：本次之前已连续出现同签名的次数——1 次 → `recall_first`，≥2 次 → `halt`。换签名则清零。
4. **`verify_code` 的 `check_command` 需要 `policy.allow_subprocess=true`**，否则直接记为 violation；命令用 `shlex` 拆分（Windows 用 `posix=False` 保反斜杠）。安全红线不靠默认放行。
5. **`recall_experience` 的 `recommendation` 阈值**：精确环境匹配且 top1 score ≥ 0.5 → `use_capsule`；环境降级或分数偏低 → `verify_before_use`；无命中 → `no_match`。poisoned / deprecated 永不返回，quarantine 默认不返回。

### `check_budget` 决策矩阵（确定性规则 + 核心模块信号）

确定性预算/循环规则始终第一优先级（`entropy_score` 仍为单任务启发式）：

| 条件（按优先级） | decision | tier |
|---|---|---|
| `estimated_tokens > remaining` | `halt` | `none` |
| 同签名连续 ≥2 次无进展 | `halt` | `none` |
| 同签名第 2 次（attempt≥2） | `recall_first` | `none` |
| `attempt_count > max_retries(3)` | `halt` | `none` |
| 预估 > 剩余预算一半 / attempt≥3 | `downgrade` | `small` |
| 其他 | `allow` | `standard`（explore → `reasoning`） |

在其之上接入两个真实核心模块（`paladin/gating/budget_bridge.py`，只读信号 + 异常兜底）：

- **MetacognitionGate（任务级）**：传 `task_signature`（可选 `risk_level=low|normal|high`）时调用
  `MetacognitionGate(audit_enabled=False, store_path=<capsule store>).assess(...)`，结果挂在
  `metacognition{allow, confidence, zone, recommended_path, reason}`。当门控否决（如缺失区 / 置信度不足）
  且 `attempt_count >= 2`、`action_type ∈ {retry, llm_call, tool_exec}`、原决策为 `allow`/`downgrade` 时，
  升级为 `recall_first`（tier `none`）——先召回经验再决定是否继续花预算；预算耗尽 / 连续同错 / 超上限等硬熔断仍优先。
- **EntropyBudget（库级）**：调用 `EntropyBudget(<capsule store>).compute_entropy()`，结果挂在
  `store_health{total_experiences, entropy_score, diversity_score, redundancy_score, coverage_score,
  decay_count, expansion_suggestions}`。库健康度按统一投影统计，纳入 QUARANTINE / DEPRECATED、排除 POISONED；
  覆盖率与熵基于可召回（ACTIVE）索引，因此新写入未晋升时 `entropy_score=0` 属预期。
- **缓存**：门控信号按 (store, task_signature, risk_level) 缓存 15s，库健康度按 store 缓存 30s（目录 mtime 变化即失效），`cached` 字段标识是否命中。
- **兜底**：任一模块抛错 → 对应信号 `{"available": false, "error": ...}`，`degraded` 列出降级原因，
  决策自动退回纯确定性规则，不阻断门禁调用。
- **入参严格校验**：`attempt_count` 非整数 / bool / <1、`estimated_tokens` 或 `remaining_budget_tokens` 为负、
  `risk_level` 非法、`task_signature` 非字符串均直接返回 `{"error": ...}`。

> 诚实标注：`MetacognitionGate.assess()` 与 `EntropyBudget.compute_entropy()` 都不是在线按次门控——
> 前者是单点任务评估，后者是批量库指标；`check_budget` 把它们作为信号源叠加在确定性规则上，
> 并已改为独立检索引擎实例（不共用全局单例，避免多经验库串索引）。
>
> **真实扣费账本**（`paladin/experience/budget_ledger.py`）：`check_budget` 按 `task_id` 跨调用累计
> `estimated_tokens` / `actual_tokens`，落盘到胶囊库目录之外（`<store>.parent/.paladin-budget-ledger.json`，
> 避免改动库目录 mtime 误伤信号缓存），进程重启后从磁盘续读。调用方不传 `remaining_budget_tokens` 时，
> 从账本推算当前剩余（`budget_source=ledger`），累计耗尽仍会 `halt`；`accounting{}` 返回累计估/实消耗、
> 剩余预算与 `persisted`。写盘失败 fail-open，绝不阻断门禁决策。

---

## 二、v1 `experience_store` → Schema v2 迁移

### 2.1 对草案代码的两处数据缺陷修正

| 草案写法 | 问题 | 修正 |
|---|---|---|
| v2 分支手工 `ExperienceCapsule(...)` 且 `evidence=None` | **丢证据**：读一条 active 的 v2 胶囊会变回 quarantine，双读单写直接降级 | `is_v2_record(raw)` → 一律 `ExperienceCapsule.from_dict(raw)`，evidence / reputation / history 完整往返（有回归测试 `test_idempotent_and_v2_roundtrip_preserves_active`） |
| v1 映射只认 `problem/task/solution/code…` 别名 | 仓库真实 `Experience` 字段是 `problem_signature / repaired_code / error_type / error_message / success / tool_name`，全部识别不到，触发词与解法会变成空串 | 同时识别**真实字段 + 草案别名**，真实字段不落入 `legacy_fields` |

### 2.2 三条硬规矩

- **零破坏**：现有 `ExperienceStore.add_experience` / `find_similar` 与 8 个测试原样不动；迁移层是新文件，只做加法。
- **双读单写**：读时 v1 记录在内存惰性转换（不主动改盘）；写时一律落 Schema v2（`<capsule_id>.json`）。
- **不伪造证据**：v1 的 `success=True` 如实映射为 `evidence.passed=True` 但 `validator_version="paladin-v1-migration"`、`reproduction_count=0`，状态仍是 `QUARANTINE`，必须经另一 Agent 复现才晋升。

### 2.3 字段映射（`migrate_record_to_v2`）

| v1 字段 | v2 |
|---|---|
| `problem_signature` / `problem` / `task` / `description` | `trigger_pattern` |
| `repaired_code` / `patch` / `code` / `solution` | `patch_or_snippet`（`solution`/`lesson`/`fix` 另进 `solution_summary`） |
| `error_type` + `error_message` | `error_signature = normalize_error_signature(...)` |
| `steps` / `actions` | `solution_steps` |
| `success` + `error_type` | `evidence{passed=success, validator_version=paladin-v1-migration, …}` |
| `timestamp` | `created_at` / `evidence.verified_at` |
| `id` | `capsule_id`（自动补 `cap_` 前缀；无 id 则内容哈希确定性生成） |
| 无 `solution` 但有 `repaired_code` | `solution_summary = "v1 修复记录 (<error_type>)"` |
| 其余未识别字段 | `extra.legacy_fields`（原样保留） |
| —— | `status = quarantine`，`reputation = 0.5`，`env` 缺省 `os=any, py=3.10, tags=[legacy-v1]` |

### 2.4 离线批量迁移 CLI

```bash
# 默认 dry-run：只统计，不改盘
paladin migrate-experience <store_dir>

# 真正执行：逐文件先写 <name>.json.v1.bak 备份，再原地升级
paladin migrate-experience <store_dir> --apply
paladin seed-examples --store ~/.paladin/capsules   # 写入 4 条防幻觉种子胶囊（幂等）
```

`migrate_record_files()` 已实测：dry-run 不写盘、apply 生成 `.v1.bak` 且原内容一致、重复执行幂等（第二次 v1 计数归 0）。

### 2.5 存量经验"自然淘洗"

迁移后不人工逐条审：常被用到且有效的老经验在 1 次跨 Agent 复现后自动 `active`；从未再命中的随 TTL（默认 90 天）自动 `deprecated`。

---

## 三、模块落地位置（已落位）

| v2 kit 文件 | 目标路径（仓库现状） |
|---|---|
| `capsule.py` | `paladin/experience/capsule.py` |
| `migration.py` | `paladin/experience/migration.py` |
| `store.py` | `paladin/experience/store.py`（与旧 `paladin/experience_store.py` 并存） |
| `mcp_tools.py` | `paladin/experience/mcp_tools.py`：5 个工具 + `PaladinTools.dispatch` |
| `mcp_server.py` | `paladin/integrations/paladin_mcp_server.py`（替换旧 v0.1 的 3 工具版）：stdio 握手 / tools/list / tools/call / ping；经验库默认 `~/.paladin/capsules`，可用 `--store` 或 `PALADIN_CAPSULE_DIR` 覆盖 |
| `migrate_cli.py` | 合并进 `paladin/cli.py` 的 `paladin migrate-experience` 子命令（默认 dry-run） |

> 写入侧已切换：`paladin/experience_store.py` 的 `ExperienceStore.add_experience` 默认单写
> Schema v2（`cap_*.json`，QUARANTINE 隔离、不伪造跨 Agent 复现证据，`index.json` 保留旧键
> 并追加 `schema_version` / `capsule_id` / `status`）；设 `PALADIN_WRITE_SCHEMA=v1` 或构造
> 参数 `write_v2=False` 可秒级回退旧 v1 写入格式。读取侧由下方投影层兼容存量 v1 文件。

## 四、本地验证

```bash
cd paladin-agent-repo/migration-kit
python -m pytest -q           # 230 passed（8 冒烟 + 74 v2 + 1 CLI + 4 读取投影 + 4 写入 v2 + 15 check_budget 信号 + 15 PreToolUse Hook + 30 存在性核验/种子胶囊/最近邻建议/Skill 同源回归 + 13 核验轨迹 + 13 事实来源核验 + 10 证据卡/CLI）
```

## 五、读取侧 v2 投影（与旧 `experience_store` 共存）

`semantic_search.py` 与 `experience_graph.py` 都是直接扫描经验库目录的 `*.json`，
不经过 `ExperienceStore`；而 `ExperienceStore.find_similar()` / `topo_find_similar()`
拿到语义命中文件名后还会二次打开原始 JSON。因此投影层统一放在
`paladin/experience/store.py`，供三个调用方共用，**不修改存量文件**：

| 函数 | 作用 |
|---|---|
| `project_capsule_for_search(capsule)` | 把 v2 胶囊映射为 v1 读取方期望的字段 |
| `project_record_for_search(raw, ...)` | 单条记录：v1 原样返回；v2 先按状态过滤再投影 |
| `iter_projected_records(store_dir, ...)` | 遍历目录（支持单 dict / list 文件），产出 `(filename, projected)` |
| `read_projected_record(store_dir, filename, ...)` | 按命中文件名再读一次并投影，供 `ExperienceStore` 封装层使用 |

### 字段映射

| v2 胶囊字段 | v1 读取方字段 |
|---|---|
| `trigger_pattern` | `problem_signature` |
| `error_signature` | `error_message` / `error_signature`（同时参与 `_build_search_text`） |
| `solution_summary` | `action` |
| `solution_steps` | `solution_steps`（拼成文本参与索引） |
| `patch_or_snippet` | `repaired_code` |
| `evidence.passed` | `success` |
| `created_at` | `timestamp` |
| `extra.tool_name` / `extra.v1_tool_name` | `tool_name` |
| `capsule_id` / `status` / `reputation.score` | `capsule_id` / `capsule_status` / `reputation_score` |

### 过滤开关（默认安全）

- **v1 记录**：无状态字段，原样进入索引，保持既有检索行为不退化。
- **v2 胶囊**：默认只纳入 `ACTIVE`；`include_quarantine=False`、`include_poisoned=False`、
  `include_deprecated=False` 三个开关分别放行 `QUARANTINE` / `POISONED` / `DEPRECATED`。
- 开关在 `SemanticSearch.build_index(..., **flags)` 与 `ExperienceGraph.build(..., **flags)` 上暴露；
  `poisoned` 毒经验默认不会进入检索或推荐结果。
- `paladin/experience_store.py` 的 `find_similar` / `topo_find_similar` 已改用
  `read_projected_record`，命中 v2 记录时不会再读出空字段。

## 六、PreToolUse 硬门禁 Hook（可选强制执行）

入口：`paladin/integrations/paladin_hook.py`（`python -m paladin.integrations.paladin_hook`，零依赖），
把 MCP `verify_code` 的同一套 AST 策略检查挂到宿主工具执行之前。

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

### 退出码契约

| 场景 | 退出码 | 行为 |
|---|---|---|
| `verify_code` 发现违规（含 AST 别名 / `getattr` 绕过） | `2` + stderr `[paladin-gate BLOCKED]` | 硬拦截，宿主把违规原因反馈给 Agent |
| 合法代码 / 无 Python 目标 / 非目标工具 | `0`，stdout/stderr 静默 | 放行 |
| 坏 JSON / 扫描器异常 / `verify_code` 内部报错 | 默认 `0` + stderr `[paladin-hook] internal error ... (fail-open)` | Fail-Open，不卡死开发 |
| 同上，但传 `--strict` 或设 `PALADIN_HOOK_STRICT=1` | `2` + stderr `(fail-closed)` | Fail-Closed |

### 覆盖范围（第一版，诚实边界）

- **Write / write_file**：`.py` / `.pyw` 全文 AST 扫描。
- **Edit / MultiEdit**：只扫本次改动引入的片段（`new_string`），不扫全文件——避免把文件里既有的
  合法代码（如 subprocess 跑测试/CI）一并误拦；片段先尝试直接解析 / 包进函数体解析（不误杀缩进的局部编辑），
  仍无法解析且命中高危正则（`os.system`、`os.popen`、`eval/exec/__import__` 等）才拦截。
- **Bash / Shell / run_terminal_cmd**：仅提取内联 `python -c "..."` 与 `python - <<EOF ... EOF` 代码做 AST 扫描
  （Shell 是 Cursor 原生 `beforeShellExecution` 事件经 `cursor_hook.py` 归一化后的工具名）。
- **未覆盖**：shell 重定向写 `.py`（`echo ... > a.py`）、非 `.py` 文件（`.sh` / `.ipynb`）、`pip` / `npm` 等命令，
  以及不经过宿主的执行路径。已按 **Claude Code PreToolUse** 的 stdin JSON / exit-code 契约实现并测试；
  **WorkBuddy 走该协议**（`~/.workbuddy/settings.json`）；**Cursor 走原生 `~/.cursor/hooks.json`**
  （`{"version":1,...}`，事件 camelCase，文件工具名 Write/StrReplace，shell 走 beforeShellExecution），
  由 `cursor_hook.py` 薄适配层归一化成同一 payload，核验逻辑零改动复用。
- **`check_budget` 不在 Hook 内调用**：Hook 每次调用是无状态的（没有可靠的 attempt 历史），只做 `verify_code`；
  重复打转 / 预算熔断仍由 MCP 侧 `check_budget` 负责（后续可加 session 级状态文件再做联动）。

### 测试

`migration-kit/tests/test_paladin_hook.py` 共 15 条：危险 Write 拦截、安全 Write 放行、非 `.py` 跳过、
Edit / MultiEdit 完整文件还原拦截、缺失文件片段兜底（安全片段 / 危险片段 / 无法解析正则兜底）、
Bash 内联 `python -c` 与 heredoc、普通 Bash 不建 store、Fail-Open 与 `--strict` Fail-Closed、异常降级、空 stdin、子进程 `-m` 入口端到端。

## 七、防幻觉：存在性核验（undefined_reference）与种子胶囊

针对「Agent 凭记忆编 API / 路径」的幻觉，`verify_code` 在 AST 危险调用检查之外默认开启**存在性核验**：

- `import ghost.module` / `from ghost.module import X`：模块不在 cwd、cwd/src、文件所在目录、sys.path（或 `policy.reference_roots`）中 → `undefined_reference: module '...' not found`。
- `from pkg.mod import Missing`：模块存在但顶层无该符号（且非子模块）→ `undefined_reference: module '...' has no symbol 'Missing'`。
- 相对导入仅当传入 `file_path` 且文件位于 cwd 之下时解析；无法解析时跳过，避免误报。
- 符号检查基于源码 AST（含 if/try 块内的定义/赋值/导入），遇到 `*` 导入、`__getattr__`、二进制扩展、命名空间包等动态情况一律跳过。
- 兼容开关：`policy.check_references=false` 可关闭；`policy.reference_roots=[...]` 可追加搜索根目录。

实测：`from paladin.entropy_budget import EntropyBudget` 会被拦（真实路径是 `paladin.gating.entropy_budget`），
`from paladin.experience.capsule import Experience` 会被拦（真实类名 `ExperienceCapsule`），
真实导入与 stdlib 常见导入（`os.path` / `typing` / `concurrent.futures` / `__future__`）不误报。

**种子胶囊**：`paladin seed-examples --store <dir>` 把本轮真实踩过的 4 个幻觉（entropy_budget 路径、metacognition_gate 签名、Experience.action 字段、paladin validate 命令）写成 Schema v2 胶囊，
幂等写入；每条带有效 evidence，并由独立 `paladin-repo-verifier` 记一次 success 晋升 ACTIVE（`extra.seed=true` 明示种子身份，不冒充线上真实复现）。

**最近邻建议**：`module ... not found` / `has no symbol ...` 报错末尾会附 `(did you mean: '...'?)`（最多 2 个候选）。
模块建议只扫描项目根（cwd、cwd/src、文件目录、`reference_roots`）下的 `.py` 模块点路径，**不扫 sys.path**；
符号建议从目标模块静态顶层符号里取。打分规则（`_match_score`，纯 `difflib`）：

- 单段目标（顶层模块名 / 符号名）：直接用整体 `SequenceMatcher.ratio`；
- 点路径目标：`0.5 * 整体 ratio + 0.5 * 末段（模块名）ratio`，且两端根包名必须一致或相似（ratio ≥ 0.7），
  避免 `paladin.` 公共前缀把 `paladin.app` / `paladin.cli` 这类短模块抬成噪声建议；
- 取 score ≥ 0.62 且与最佳候选相差 ≤ 0.05 的 top-2（`gap` 收紧后多候选噪声清零）。

实测（全仓库 61 个 paladin 模块的 typo 变体 + 629 个符号 typo 变体）：top-1 命中 100%、多候选噪声 0；
`paladin.capsule` → `paladin.experience.capsule`（不再指向 paladin.app / cli），`paladin.xyz`、`configs`、`myproj.core` 均无建议。
（例如 `paladin.entropy_budget` → `paladin.gating.entropy_budget`，`Experience` → `ExperienceCapsule`）。

**WorkBuddy 侧 Skill 分发**：`skills/paladin-anti-hallucination/`（`SKILL.md` + `scripts/verify_imports.py`，零依赖）
把同一套规则带给 WorkBuddy：三条铁律（无证据不写存在性断言 / 落盘 `.py` 前核验 / 结论分「已验证 / 未核实」）+ 脚本（报错同样附建议）。
复制到 `~/.workbuddy/skills/` 即被 WorkBuddy 发现。脚本仍是 `verify_code` 规则的独立副本，但 `migration-kit/tests/test_anti_hallucination_skill_regression.py`
用真实幻觉样本对两边做判定级 + 违规文本级对比，改动导致漂移会失败；还锁定三类静态盲区（属性级 / CLI 子命令 / 星号导入）与 `0/1/2` 退出码。

**核验轨迹（执行循环内嵌监控）**：`verify_code`（MCP）与 `verify_imports.py`（零依赖脚本）每次核验都追加一条
到 `~/.paladin/verify-trace.jsonl`（`PALADIN_VERIFY_TRACE` 覆盖路径），字段 `ts / verifier / subject /
verdict / violations / fix_state`。三态与 `verify_claim` 对齐；`fix_state=after_fix` 由「同一 subject 上一条非通过」
自动判定，形成 `blocked → 修正 → verified` 的可回看闭环。轨迹是旁路证据：写盘失败静默跳过，绝不改变门禁判定。
`paladin verify-log --last 20 [--json]` 回看（汇总含 total/verified/unverified/blocked/after_fix）。
「实时」两条路：优先挂 PreToolUse 硬门禁（`bootstrap.py --hook --target workbuddy|cursor|all`，真无感），
兜底靠 Skill 里的硬节拍——**落盘即验、验后即记、blocked 必闭环**。
对应测试 `test_verify_trace.py`（13 条）覆盖落盘/三态/fix_state/旁路降级/双入口/CLI/副本一致。

**诚实边界**：存在性核验只能发现「模块 / 顶层符号不存在」这类结构性幻觉，发现不了属性级（如 `exp.action`）和运行时语义错误；
依赖动态 `__getattr__` / 星号导入的模块会被跳过；Hook 调用 verify_code 时使用真实 cwd 做根目录，未覆盖 shell 重定向写文件等路径。
