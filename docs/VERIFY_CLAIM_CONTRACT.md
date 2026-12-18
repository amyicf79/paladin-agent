# verify_claim 契约（通用存在性核验）

面向任意 Agent / Skill：把「这条断言有没有证据」从「这段代码能不能跑」里拆出来。
**advisory 优先，不默认拦截**——是否 hard-block 由宿主决定（见下方门禁分级）。

## 一、三态（唯一判定口径）

| 状态 | 含义 | 可否拦截 |
|---|---|---|
| `verified` | 有明确证据确认断言成立 | 否 |
| `unverified` | 没证据 / 没适配器 / 动态或事实类 / 适配器异常 | **否**（留白） |
| `blocked` | 有明确反证确认断言不成立 | 是（唯一可拦截态） |

铁律：**缺证据 ≠ 断言为假**。适配器异常、无法解析、动态导出、未知 kind 一律 `unverified`。
统一入口保证 `blocked` 必须带 evidence，否则自动降级为 `unverified`（见 `claim.py`）。
`verify_claim()` 永远返回结果，不抛异常；降级时 `degraded=true` 且 `reason` 说明原因。

## 二、调用方式

```python
from paladin.verification import verify_claim

r = verify_claim(
    {"kind": "python_import", "module": "paladin.gating.entropy_budget",
     "symbol": "EntropyBudget"},
    source="auto",                 # auto | 适配器名；缺省 auto
    root=Path("."),                # 项目根，缺省 cwd
    policy={"check_references": True},
)
r.status      # ClaimStatus.VERIFIED / UNVERIFIED / BLOCKED
r.passed      # True 除非 BLOCKED
r.evidence    # 证据/反证字符串列表
r.reason      # 判定理由（unverified 时必非空）
r.to_dict()   # JSON 友好输出
```

claim 传字符串时归一化为 `{"kind": "text", "text": ...}` → 无适配器 → `unverified`。

## 三、内置 claim 类型

| kind | 必填字段 | 适配器 | 能 `blocked` 的条件 |
|---|---|---|---|
| `python_import` | `module`，可选 `symbol`/`file_path` | `python_ast`（复用 verify_code 规则） | 模块或顶层符号在项目中不存在 |
| `python_code` | `code` | `python_ast` | 代码里导入的模块/符号不存在 |
| `cli_subcommand` | `subcommand`，可选 `targets`（默认 `paladin/cli.py`） | `repo_grep` | 入口文件可读且未注册该子命令 |
| `path_exists` | `path`（root 内相对路径） | `repo_grep` | 该相对路径在 root 下不存在 |
| `symbol_exists` | `path` + `symbol` | `repo_grep` | 目标文件顶层无该定义 |
| `source_grounded` | `text` + `source_text`，可选 `source_ref`/`as_of` | `source_grounding` | 来源里同上下文同单位但数值不同的明确反证 |

- 绝对路径、`..`、`..` 之外的路径、非法符号名 → `unverified`（不做越界断言）。
- `source_grounded` 判的是「断言的可核对原子是否被给定来源支撑」（grounding），**不是断言是否为真**。
  缺 `source_text` → `unverified`（交证据是硬约束）；同类同上下文不同数值 → `blocked`；搜不到一律留白。
  `fact` kind **故意不注册**，裸事实无来源仍 `unverified`——必须显式用 `source_grounded` 才可能 `verified`。
- `fact` / `text` / 未知 kind → `unverified`。
- 动态导出、`*` 导入、`__getattr__`、二进制扩展 → `unverified`（宁可留白，不要误杀）。

## 四、适配器接口（贡献新适配器照此实现）

```python
def my_adapter(claim: dict, root: Path, policy: dict) -> AdapterResult: ...
# AdapterResult(status=ClaimStatus.XXX, evidence=[...], reason="...", raw={...})
from paladin.verification.claim import register_adapter
register_adapter("my_adapter", my_adapter, kinds=["my_kind"])
```

约束：
1. 只返回三态之一；`blocked` 必须附 evidence。
2. 拿不准就 `unverified`；不猜、不把搜索未命中当反证。
3. 不写盘、不发网络、不执行用户代码（与 verify_code 的 AST 安检边界一致）。
4. 注册同名适配器会覆盖，便于测试替身；`auto` 分派走 `kinds`。

## 五、门禁分级（宿主怎么用）

| 级别 | 适用 | 动作 |
|---|---|---|
| advisory（默认） | 交付前自检、回复里的事实断言 | `unverified` 只标注「未核实」；`blocked` 提示修正 |
| 软提示 | 数字、签名、事实类 | 给来源 + 置信度，不拦 |
| 硬门禁（opt-in） | 落盘 `.py` 前、结构事实明确 | 仅 `blocked` 拦截；`unverified` 仍放行但需显式标注 |

Hook / PreToolUse 属于硬门禁通道，默认 Fail-Open；是否启用由用户决定，不进默认路径。

## 六、与 verify_code 的关系

- `verify_code`：Python 代码落盘前的 AST 安检 + 存在性核验 + 可选验证命令，产出 evidence 胶囊证据。
- `verify_claim`：任意断言的存在性核验，语言/场景无关，产出三态判定。
- `python_ast` 适配器直接调用 `verify_code` 同源的 `_check_references`，规则不分叉；
  回归测试锁定两边判定一致，改规则必须两边同步。
- 两者都不做属性级 / 运行时语义核验；`verified` ≠ 行为正确，仍需测试或实跑。

## 七、证据卡（从判决到证据）

`paladin.verification.evidence_card.render(result)` 把三态结果渲染成可注入上下文的文本块：
带断言、来源/出处/时间、逐条依据、三态边界提示。**判决可以被忽略，证据一旦进入上下文就必须面对。**
`verified` 卡明确标注「来源支撑 ≠ 事实为真」；`unverified` 卡指出缺什么；`blocked` 卡列反证。

CLI 入口（无需 MCP，零依赖）：
```bash
paladin verify-fact --text "公司成立于 1999 年" \
  --source "该公司成立于 1999 年" --source-ref "report-42" --as-of 2026-12-18
```
`--source-file` 从文件读来源，`--json` 机器可读；`blocked` 时退出码 1，其余 0。

定位：Paladin 从「判决式门禁」转向「证据基础设施」。前者产出可忽略的 verdict，后者产出带来源与边界的
evidence。结构幻觉用 `python_ast`/`repo_grep`，事实幻觉用 `source_grounding`。

## 八、检索增强编排（research_claim）

`paladin.verification.research_claim(text, retriever)` 把「取来源」与「核验来源」解耦。检索器是注入的回调
`retriever(query, limit) -> sources`（返回 `RetrievedSource` 列表，或含 `text/ref` 的 dict / `{"sources":[...]}`），
全部来源拼进 `source_text` 后交给 `source_grounding` 判定，出处经 `source_ref` 单独传（不参与原子匹配）。

- 核心库零依赖、不联网：CI 用返回固定来源的假检索器验证整条编排，不需要票据。
- 检索器缺失 / 返回空 / 抛异常 → `unverified`（后者带 `degraded=True`），绝不伪造来源、绝不判 blocked。
- 出处不放进 `source_text`：其中的数字会落入 grounding 数字原子的前缀窗口，误伤判定。

### 腾讯文档桥接（WorkBuddy 侧，不进 CI）

`skills/paladin-anti-hallucination/scripts/tdoc_sources.py` 是可选的取来源实现：
调 `tencentdocs.py tdoc_call`（`manage.search_file` → `get_content`），票据由宿主注入，
输出 `{"sources":[...], "error":...}`。两条硬纪律：
1. **先 `tdoc_schema` 再传参**——`--search-args` / `--content-args-template` 由调用方查过 schema 后显式传入，
   脚本不内嵌任何猜测的 API 参数；工具参数变了也不会静默出错。
2. **取不到就留白**——无票据 / 无命中时输出 `sources: []` 并写明原因（exit 1），不伪造内容。

闭环用法：
```bash
python skills/.../scripts/tdoc_sources.py --query "营收 30%" \
  --search-args '{"query":"营收"}' --content-args-template '{"file_id":"{id}"}' > sources.json
paladin verify-research --text "营收增长 30%" --sources-json sources.json
```
`blocked` 退出码 1，其余 0。当前 WorkBuddy 未授权腾讯文档连接器时，桥接脚本按上述纪律优雅降级。
