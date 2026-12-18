---
name: paladin-anti-hallucination
displayName: 防幻觉核验规程（先查证再写 API）
description: 写代码 / 改仓库 / 引用 API 前，强制先 grep 真实定义与签名，再用 verify_code 或 verify_imports.py 做存在性核验，避免凭记忆编造模块路径、类名、字段名、函数签名、CLI 子命令。触发词：写代码、改仓库、引用 API、不确定签名、凭记忆、幻觉、verify_code、recall_experience、编造 API、模块不存在、路径不存在、函数签名、import 报错、代码生成、MCP 门禁、paladin、防幻觉。
version: 1.0.0
agent_created: true
---

# 防幻觉核验规程（WorkBuddy 侧）

MCP 是 **advisory**：模型不主动调 `verify_code` / `recall_experience` 就等于没有门禁。
本 Skill 用**流程约束**补上这一步：只要涉及「仓库里有什么 API / 路径 / 签名」，先给证据，再写代码。

## 触发条件（命中任意一条就用）

- 要写/改 `.py`，或给出 `import`、`from ... import ...`、模块路径。
- 要引用某个类名、函数名、字段名、方法签名、返回类型、CLI 子命令、测试数量。
- 粘贴或采纳「草案 / 外部 AI 给的代码 / 凭印象的接口」。
- 准备说「已实现 / 已通过 / 可以调用 / 在 xxx 文件里」之前。

## 三条铁律

1. **没有证据不写存在性断言**
   路径、类、函数、签名、子命令，在说「有 / 已实现 / 可调用」前，必须有 `grep` / `ls` / `inspect` 输出或已跑通的测试作为证据。
   草案、记忆、其它 AI 生成的代码一律先当**未核实假设**。
2. **落盘 `.py` 改动前必须过存在性核验**
   优先调 Paladin MCP `verify_code`；没挂 MCP 时跑本 Skill 的脚本。出现 `undefined_reference` 必须修掉，或明确降级为「未核实」，**不许沉默放行**。
3. **结论分层**
   交付回复里区分「已验证（附 `file:line` 或命令输出）」与「未核实（推断/待确认）」。不确定就直说不确定，不许把猜测写成成立事实。

## 操作步骤

### 1. 先 grep 定义（不要先写代码）

```bash
git grep -n "class <Name>\|def <func>" -- "*.py"
git grep -n "add_parser\|add_argument" -- paladin/cli.py      # CLI 子命令是否真的存在
git grep -n "<symbol>" -- "*.py"                              # 字段名 / 常量名
```

找不到 → 结论就是「不存在」，不要换个名字接着猜；若确实需要新 API，先写实现再引用。

### 2. 核对真实签名（必要时 import 看 inspect）

```bash
PYTHONPATH=. python -c "import inspect, paladin.gating.entropy_budget as m; print(inspect.signature(m.EntropyBudget.__init__)); print(inspect.signature(m.EntropyBudget.compute_entropy))"
```

注意：`inspect` 看到的是「导入后真实对象」，比源码 grep 更能确认参数名与默认值；导入前确认不会触发副作用（配置加载 / 文件写入）。

### 3. 落盘前跑存在性核验

**方式 A（推荐，已挂 paladin-gate MCP）**：调用 `verify_code`

```json
{
  "code": "<完整新代码或片段>",
  "file_path": "paladin/experience/foo.py",
  "policy": {"check_references": true, "reference_roots": ["<仓库根目录>"]}
}
```

要求 `passed == true` 且 `violations == []`；若有 `undefined_reference`，按提示定位真实模块/符号后修正。

**方式 B（无 MCP 时的零依赖兜底）**：

```bash
python ~/.workbuddy/skills/paladin-anti-hallucination/scripts/verify_imports.py path/to/changed.py --root .
# 或直接从 stdin 检查代码片段：
printf 'from pkg.mod import Thing\n' | python ~/.workbuddy/skills/paladin-anti-hallucination/scripts/verify_imports.py - --root .
```

退出码 `0` = 通过，`1` = 有 `undefined_reference` 或语法错误，`2` = 用法错误。相对导入需要按文件路径检查（脚本传入文件即可解析，`--root` 指定包根）。

报错末尾会附最近邻建议 `(did you mean: 'paladin.gating.entropy_budget'?)`（模块 / 符号两类，`difflib` 相似度，不扫描 stdlib）；按建议修正后**重跑**直到退出码 0。

**方式 C（仓库自身就是 paladin-agent 时）**：`verify_imports.py` 与 `verify_code` 同源规则；修改完成后仍要跑对应 pytest 验证运行时行为。

### 4. 经验闭环（MCP 可用时顺带做）

- 反复踩的坑 / 复杂修复前：`recall_experience(query=..., env={os_name, python_version})`。
- 采纳胶囊并验证后：`report_outcome(capsule_id, outcome="success"|"failure", agent="<你的名字>")`。
- 确认了新的「编造 API」事实：`record_experience(...)` 或直接用种子库 `paladin seed-examples --store ~/.paladin/capsules`（4 条本轮真实幻觉，幂等）。
- 胶囊默认 `quarantine`，需另一个 Agent 独立复现才晋升 `active`；不要伪造复现证据。

## 真实反例（本轮踩过的坑）

| 凭记忆写的（错） | 仓库真实（先 grep 才看到） |
|---|---|
| `from paladin.entropy_budget import EntropyBudget` | `from paladin.gating.entropy_budget import EntropyBudget`，入口 `compute_entropy() -> EntropyReport` |
| `paladin.metacognition_gate.decide()` | `paladin.gating.metacognition_gate.MetacognitionGate.assess(task_signature, risk_level) -> GateDecision` |
| `Experience.action` | `Experience` 字段里没有 `action`；`ExperienceStore` 是 dataclass，无自定义 `__init__` |
| `paladin validate` 命令 | CLI 只有 `init / demo / optimize / run / migrate-experience` |

对照：上面这些错在 `verify_code` 或 `verify_imports.py` 下都会以 `undefined_reference` 被拦下（模块不存在 / 无该符号）。

## 核验边界（要诚实告知）

- 只做**静态结构核验**：能发现「模块不存在」「模块顶层无此符号」；发现不了属性级（`obj.method` 不存在）、参数顺序错误、运行时语义错——这类必须靠 `inspect` 或实际跑测试。
- 模块含 `*` 导入、`__getattr__`、二进制扩展、命名空间包时，符号检查会跳过（宁可漏报，不要误杀合法动态代码）。
- 仅当确实要引入合法动态导入时，才允许 `policy.check_references=false`，并在回复里写明原因。
- 存在性核验通过 ≠ 行为正确：测试通过 / 真实运行过才能说「已实现并验证」。

## 交付前自检清单

- [ ] 本次新增/修改的 `.py` 已跑 `verify_code` 或 `verify_imports.py`，输出无 `undefined_reference`
- [ ] 回复里引用的每个路径、类名、函数名/签名都有 `grep` / `inspect` / 测试输出作证据
- [ ] 没有把草案、记忆或别人给的代码当成已验证事实
- [ ] 未核实项已单独标注「未核实」；没有悄悄省略
- [ ] 结论先于执行步骤；关键数字与实测结果来自真实命令输出
