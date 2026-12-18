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

- 绝对路径、`..`、`..` 之外的路径、非法符号名 → `unverified`（不做越界断言）。
- `fact` / `text` / 未知 kind → `unverified`，提示需要事实检索适配器（尚未实现）。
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
