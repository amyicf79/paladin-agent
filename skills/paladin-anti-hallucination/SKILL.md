---
name: paladin-anti-hallucination
displayName: 防幻觉核验规程（先出示证据，再下断言）
description: 任何 AI 断言（API 路径、类名、字段、签名、CLI 子命令、配置、数值、事实）输出前，强制先找证据并用 verify_claim 或对应核验器判定三态，避免凭记忆编造。触发词：写代码、改仓库、引用 API、不确定签名、凭记忆、幻觉、verify_claim、verify_code、recall_experience、编造 API、路径不存在、函数签名、代码生成、MCP 门禁、paladin、防幻觉、事实核查。
version: 2.0.0
agent_created: true
---

# 防幻觉核验规程（通用 WorkBuddy Skill）

AI 会在「记不清」的地方自信编造：模块路径、类名、字段名、命令行参数、配置项、数字、日期、来源。
MCP 是 **advisory**：模型不主动核验，门禁就等于没有。本 Skill 用**流程约束**补上这一步——
**只要准备说「有 / 是 / 已实现 / 等于 X」，先出示证据，再下断言。**

## 触发条件（命中任意一条就用）

- 准备引用某个**存在性断言**：路径、模块、类、函数、字段、签名、CLI 子命令、配置项、测试数量。
- 准备引用某个**事实断言**：数值、日期、版本号、来源、别人说过的话。
- 粘贴或采纳「草案 / 外部 AI 给的代码 / 凭印象的接口 / 记忆里的数据」。
- 准备说「已实现 / 已通过 / 可以调用 / 在 xxx 文件里 / 确实是 X」之前。

## 三条铁律（与语言、场景无关）

1. **没有证据不写存在性断言**
   说「有 / 已实现 / 可调用 / 是 X」前，必须有 `grep` / `ls` / `inspect` / 检索输出 / 已跑通的测试作为证据。
   草案、记忆、其它 AI 生成的内容一律先当**未核实假设**。
2. **落盘改动前必须过存在性核验**
   优先用 `verify_claim`（通用）或 `verify_code`（Python 代码门禁）；没挂 MCP 时跑本 Skill 的零依赖脚本。
   出现 `blocked` 必须修掉，或明确降级为「未核实」，**不许沉默放行**。
3. **结论分层**
   交付回复里区分「已验证（附 `file:line` / 命令输出 / 来源）」与「未核实（推断 / 待确认）」。
   不确定就直说不确定，不许把猜测写成成立事实。

## 四步操作

### 1. 先找证据，不要先下结论

代码与仓库：
```bash
git grep -n "class <Name>\|def <func>" -- "*.py"        # 符号定义
git grep -n "add_parser\|add_argument" -- paladin/cli.py # CLI 子命令
git grep -n "<symbol>" -- "*.py"                         # 字段 / 常量
```
事实与数值：给出可追溯来源（文档链接 / 数据库查询 / 工具输出），不接受「我记得」。

找不到 → 结论是「未核实」或「明确不存在」，不要换个名字接着猜；需要新东西就先实现再引用。

### 2. 核对真实签名（必要时 import 看 inspect）

```bash
PYTHONPATH=. python -c "import inspect, paladin.gating.entropy_budget as m; print(inspect.signature(m.EntropyBudget.compute_entropy))"
```
`inspect` 看到的是导入后真实对象，比源码 grep 更能确认参数名与默认值；导入前确认无副作用。

### 3. 落盘 / 交付前跑核验

**方式 A（推荐，已挂 paladin-gate MCP）**：调用 `verify_claim`，看三态

```json
{
  "claim": {"kind": "python_import", "module": "paladin.gating.entropy_budget", "symbol": "EntropyBudget"},
  "source": "auto",
  "root": "<仓库根目录>"
}
```
三态：`verified`（有证据成立）/ `unverified`（无证据，留白，**不拦**）/ `blocked`（有反证，唯一可拦）。
完整契约见仓库 `docs/VERIFY_CLAIM_CONTRACT.md`。

Python 代码落盘前仍用 `verify_code`：要求 `passed == true` 且 `violations == []`；
出现 `undefined_reference` 按最近邻建议修正后重跑。

**方式 B（无 MCP 时的零依赖兜底）**：

```bash
# Python 导入 / 符号存在性
python ~/.workbuddy/skills/paladin-anti-hallucination/scripts/verify_imports.py path/to/file.py --root .
printf 'from pkg.mod import Thing\n' | python ~/.workbuddy/skills/paladin-anti-hallucination/scripts/verify_imports.py - --root .
```
退出码 `0` = 通过，`1` = 违规，`2` = 用法错误。报错附最近邻建议（`(did you mean: ...?)`），按建议修正后重跑。

**方式 C（仓库自身就是 paladin-agent）**：改了核验规则要跑对应 pytest；回归测试锁定 `verify_imports.py` 与 `verify_code` 判定 + 文本一致。

### 4. 经验闭环（MCP 可用时顺带做）

- 反复踩的坑 / 复杂修复前：`recall_experience(query=..., env={os_name, python_version})`。
- 采纳胶囊并验证后：`report_outcome(capsule_id, outcome="success"|"failure", agent="<你的名字>")`。
- 确认了新的「编造 API」事实：`record_experience(...)` 或 `paladin seed-examples --store ~/.paladin/capsules`（4 条真实幻觉，幂等）。
- 胶囊默认 `quarantine`，需另一个 Agent 独立复现才晋升 `active`；不要伪造复现证据。

## 门禁分级（别默认硬拦）

| 级别 | 适用 | 动作 |
|---|---|---|
| advisory（默认） | 交付前自检、回复里的事实断言 | `unverified` 只标注「未核实」；`blocked` 提示修正 |
| 软提示 | 数字、签名、事实类 | 给来源 + 置信度，不拦 |
| 硬门禁（opt-in） | 落盘 `.py` 前、结构事实明确 | 仅 `blocked` 拦截；`unverified` 仍放行但需显式标注 |

**通用 ≠ 全拦截。** 默认硬拦会把工作流卡死，用户会关掉它，等于没有门禁。

## 核验边界（要诚实告知）

- **静态结构核验**：模块不存在、顶层符号不存在、CLI 子命令未注册、仓库内路径不存在，以及**类的方法 / 字段不存在**（`Class.method()` / `instance.attr`，含 dataclass 字段、`__init__` 实例属性、项目内继承）。
- 发现不了：跨函数复杂重赋值、动态 `__getattr__` / `__getattribute__`、外部（第三方）基类、参数顺序、运行时语义、`*` 导入、二进制扩展 —— 这类返回 `unverified`，必须靠 `inspect` 或实跑测试。
- **事实类（数值 / 日期）**：`source_grounded` 判「断言的数字/日期是否被给定来源支撑」，**不判真伪**。
  没交 `source_text` → `unverified`（交证据是硬约束）；裸 `fact` 无适配器；同上下文数字冲突 → `blocked`；搜不到一律留白。
  检索取证据已接入：`research_claim(text, retriever)` 是注入式编排（核心库零依赖），来源由宿主检索器提供；
  取不到来源 / 检索器报错一律留白，**绝不伪造来源**。别拿"查了"当"已核实"。
- `verified` ≠ 行为正确，也 ≠ 事实为真：存在 ≠ 可用；来源支撑 ≠ 真实。要断言成立仍需测试 / 实跑 / 可信来源。

### 证据卡（判决可忽略，证据必须面对）

核验结果用 `evidence_card.render()`（或 CLI `paladin verify-fact`）渲染成带来源 / 出处 / 时间 / 边界的文本块，
放进回复里让证据可见。三态卡分别标注：已核实附「支撑 ≠ 为真」、未核实指出缺什么、已证伪列出反证。

```bash
paladin verify-fact --text "公司成立于 1999 年" --source "该公司成立于 1999 年" \
  --source-ref "report-42" --as-of 2026-12-18
```

### 用本地文件取来源（零依赖，无需票据）

本地目录就有可信文档时，直接用内置 `LocalFileSource` 或 CLI `--local-dir`，不用任何票据/网络：

```bash
paladin verify-research --text "公司成立于 1999 年" --local-dir ./docs --json
```

- 只扫文本文件（.md/.txt/.rst/.markdown/.org/.text），跳过 .git / __pycache__ 等噪声目录。
- 按空行切段、数字/日期原子加权排序，返回含可核对原子的相关段落；三态判定与 `source_grounded` 一致。
- 读文件失败 / 无命中 → 留白（unverified），绝不伪造来源。CI 可直接跑（无网络依赖）。

### 用腾讯文档取来源（先授权，先查 schema）

需要事实来源时，走 `scripts/tdoc_sources.py`（腾讯文档个人版，票据由宿主注入）：

```bash
# 1) 先查真实参数，绝不凭记忆拼
python tencentdocs.py tdoc_schema tencent-docs manage.search_file
python tencentdocs.py tdoc_schema tencent-docs get_content
# 2) 查过之后再传参取来源
python skills/paladin-anti-hallucination/scripts/tdoc_sources.py --query "营收 30%" \
  --search-args '{"query":"营收"}' --content-args-template '{"file_id":"{id}"}' > sources.json
# 3) 来源喂给核验，出证据卡
paladin verify-research --text "营收增长 30%" --sources-json sources.json
```

- 连接器未授权 / 无命中 → `sources.json` 里 `sources: []` 且 `error` 写明原因；此时**如实说未核实**，不要编来源。
- 出处数字不进 `source_text`，避免污染数字原子判定；核验器已处理。
- 这条链路不在 CI 里跑（CI 无票据）；CI 用假检索器验证编排。

## 真实反例（本轮踩过的坑）

| 凭记忆写的（错） | 仓库真实（先 grep 才看到） |
|---|---|
| `from paladin.entropy_budget import EntropyBudget` | `from paladin.gating.entropy_budget import EntropyBudget`，入口 `compute_entropy()` |
| `paladin.metacognition_gate.decide()` | `paladin.gating.metacognition_gate.MetacognitionGate.assess(task_signature, risk_level)` |
| `Experience.action` | `Experience` 字段里没有 `action`；`ExperienceStore` 是 dataclass |
| `paladin validate` 命令 | CLI 只有 `init / demo / optimize / run / migrate-experience / seed-examples` |

## 执行循环硬节拍（落盘即验，验后即记）

「实时」有两条路，都零人确认可用：

- **工具级 Hook（首选，真无感）**：一条命令 `bootstrap.py --hook --target workbuddy|cursor|all`
  挂 PreToolUse 硬门禁——AI 写 `.py` / 改代码 / 跑内联 Python 时被自动核验，无需「想起」要验。
  WorkBuddy 走 Claude Code 协议（`~/.workbuddy/settings.json`）；Cursor 走原生 `~/.cursor/hooks.json`
  （`cursor_hook.py` 薄适配层归一化，文件工具名 Write/StrReplace，shell 走 beforeShellExecution）。
- **执行循环硬节拍（兜底）**：即使不挂 Hook，也内嵌在每次落盘后。每写一步就走一遍这个节拍，
  不要攒到最后交付前才想起验一次：

```
准备证据(先 grep) → 落盘改动(Write/Edit) → 立刻核验 → 分层断言 → 下一轮
                                  ↑              ↓
                                  └── blocked 就修正后重验 ──┘
```

1. **落盘即验**：每个新增/改动的 `.py`，写完**当场**跑 `verify_imports.py`（或 MCP `verify_code`），不等交付。
2. **验后即记**：核验脚本自动追加一条到 `~/.paladin/verify-trace.jsonl`（`PALADIN_VERIFY_TRACE` 可改路径）。
   写盘失败不影响判定——轨迹是旁路证据，不是门禁。
3. **随时回看**：`paladin verify-log --last 20` 看这轮验了几次、抓到几次、哪几次是修正后重验（`after_fix`）。
4. **blocked 必须闭环**：出现 `undefined_reference` 按最近邻建议修正后重验；轨迹里应能看到
   同一 subject 从 `blocked` 变成 `verified`、`fix_state=after_fix`。没有这条链就等于没验。

> 轨迹三态与 `verify_claim` 对齐：`verified` / `unverified` / `blocked`。
> `unverified`（读不到文件、用法错误、事实类）留白不拦，只作记录。

## 交付前自检清单

- [ ] 本次新增/修改的 `.py` 每个都在写完当场过了 `verify_imports.py` / `verify_code`，轨迹里有对应记录
- [ ] 出现过的 `blocked` 都已修正后重验，轨迹里能看到 `after_fix` 的闭环
- [ ] 回复里引用的每个路径 / 类 / 函数 / 签名 / 数字 / 来源都有 `grep` / `inspect` / 测试 / 检索输出作证据
- [ ] 没有把草案、记忆或别人给的内容当成已验证事实
- [ ] 未核实项已单独标注「未核实」；没有悄悄省略
- [ ] 结论先于执行步骤；关键数字与实测结果来自真实命令输出
