# 迁移脚本 + 测试框架 审查报告

两批物料已原样落地（`reorganize_paladin.sh`、`pytest.ini`、`tests/`、`ci.yml`），另附修正版脚本、import 重写工具与本报告。**结论先行：原脚本能跑通“搬文件”，但跑不完整迁移；测试框架能绿，但绿得可疑。**

---

## 一、迁移脚本：5 个会真实触发的问题

| # | 问题 | 后果 | 修正版处理 |
| --- | --- | --- | --- |
| 1 | `git mv` 直接搬 untracked 文件 | `fatal: not under version control`，`set -e` 当场中断，迁移半途而废 | `git ls-files --error-unmatch` 判断，未跟踪则退回 `mv` |
| 2 | `__init__.py` 用 `touch` 建空文件 | README 承诺的 `from paladin import create_app` 直接 `ImportError`，顶层导出根本没接上 | 根包写 PEP 562 `__getattr__` 懒加载，子包写 docstring |
| 3 | shim 用 `from X import *` | 依赖 `__all__`，下划线符号丢失；模块级注册副作用会执行两次 | 改为 `sys.modules` 别名，旧名指向同一模块对象 |
| 4 | DRY RUN 下 shim 判断 `[[ -e "$old_path" ]]` | 旧文件还没搬走，判为“路径仍存在”→ 预览根本不显示 shim，演练结果失真 | 按 `moved` 标志判断，DRY RUN 如实预览 |
| 5 | 回滚建议 `git reset --hard HEAD && git clean -fd` | `git clean -fd` 会删掉本脚本、新测试等所有 untracked 文件，一次回滚把新增产物全清了 | 明确只写 `git reset --hard HEAD`，并标红警告 |

另有两处“没做完”：

- **内部 import 没改**。脚本结尾一句“视情况修正”把核心活留给人肉。迁移后 `from validator import X`、`from models.foo import X` 全断。→ 提供 `rewrite_imports.py`，默认 dry-run，覆盖四类路径改写，确认后 `--apply`。
- **benchmarks 的 `sys.path`**（上一轮 R4）。`python3 benchmarks/simulation_benchmark.py` 时 `sys.path[0]` 是 `benchmarks/`，`import paladin` 只有在已 `pip install -e .` 时才成立。修正版在收尾提示里单列验证步骤。

**正反**：脚本的防护设计（DRY RUN 默认、git mv 保历史、跳过不存在文件）方向是对的，问题都出在“安全承诺没兑现到底”——它说安全，但 untracked 场景会中断、回滚会误删、shim 会埋雷。这不是补丁能盖的，是边界条件没穷举。

---

## 二、测试框架：假绿才是最大风险

**反（要害）**：三个测试文件在函数名对不上时全部走 `pytest.skip`。这意味着——接口名没适配、功能根本没测，CI 照样显示全绿。**“绿”不等于“通过”，这里的绿大概率是跳过堆出来的。** 一个 CI 如果默认跳过等于默认没跑，它提供的安全感是负资产。

**正**：结构本身合理——`conftest.py` 注入 `ROOT` 到 `sys.path` 解决了包路径问题；import 契约测试（先测 importable）是对的方向；矩阵覆盖 3.10/3.11/3.12 合理。

具体问题：

1. `pytest.ini` 有 `--strict-markers` 但没注册任何 marker，以后加 `@pytest.mark.xxx` 会直接报错，要么注册要么去掉。
2. `ci.yml` 只在 `main/master` 触发，而迁移计划是在 `chore/reorganize-structure` 分支上做的——**分支上推了不会触发 CI**，等合回 main 才发现挂了。建议 `pull_request` 不限分支，或 `push` 加 `**`。
3. `ci.yml` 里 `pip install -e .` 是条件执行（无 pyproject 就跳过），此时靠 `conftest.py` 的 sys.path 注入兜底——能跑但脆弱，建议至少加一条 `pip install -c` 锁 pytest 版本。
4. 测试用 `getattr(..., None)` + skip 的写法，建议改成：**import 类断言硬失败，接口适配类用 `pytest.fail` 而非 skip**，逼迫一次性对齐真实函数名。

**推荐改法**：先把 3 个测试里的占位函数名替换成真实入口，把 `pytest.skip(...)` 改成 `pytest.fail(...)`，再让 CI 在迁移分支上跑起来。宁可先红，不要假绿。

---

## 三、落地文件清单

```text
paladin-migration-kit/
├── reorganize_paladin.sh          # 原脚本（存档）
├── reorganize_paladin.fixed.sh    # 修正版：5 处修复 + 收尾提示
├── rewrite_imports.py             # 新增：批量改内部 import（默认 dry-run）
├── pytest.ini                     # 原样
├── conftest.py -> tests/          # 原样
├── tests/test_validator.py        # 原样
├── tests/test_repair.py           # 原样
├── tests/test_experience_store.py # 原样
├── .github/workflows/ci.yml       # 原样
└── REVIEW.md                      # 本报告
```

## 四、建议执行顺序（修正后）

1. 新分支：`git checkout -b chore/reorganize-structure`
2. 演练：`bash reorganize_paladin.fixed.sh`（默认即 dry-run，无参数）
3. 执行：`bash reorganize_paladin.fixed.sh --apply --with-shims`
4. 改 import：`python3 rewrite_imports.py`（先看输出）→ `--apply`
5. 对齐测试：替换真实函数名，`skip` 改 `fail`
6. `pytest` 必须先过 → 更新 pyproject 入口 → `pip install -e .`
7. `git status` 人工复核 → commit → 开 PR 触发 CI

回滚只用 `git reset --hard HEAD`；**不要加 `git clean -fd`**。

---

## 五、阶段 2 前 dry-run 核对（2026-12-17，实际跑过）

真实源码上跑 `rewrite_imports.py` 后发现原工具**报“0 处替换”是假象**，拦下了两个会让迁移静默失败的问题。

### 5.1 工具本身三处 bug（已修复）

| # | bug | 后果 | 修复 |
| --- | --- | --- | --- |
| 1 | `ROOT = Path(__file__).parent` 指向 `migration-kit/` | 扫描 `migration-kit/paladin`（不存在），dry-run 永远报 0，给人“很干净”的错觉 | 照 `conftest.py` 的 `_find_project_root()` 上溯找 `paladin/` 或 `validator.py` 所在目录 |
| 2 | `MODULE_MAP` 只覆盖 41 个模块中的 24 个 | `semantic_search`（7 处）、`market_scheduler`（5 处）、`multi_agent_arbiter`（5 处）、`cognitive_zone`/`dual_path` 等 11 个被顶层引用的模块漏改，迁移后 `ModuleNotFoundError` | 补全到 38 个，归属以根目录 `__init__.py` 的 `from paladin.X` 公开声明为准 |
| 3 | `from_repl` 拼接丢 head：`from models.foo import X` → `paladin.orchestration.foo` | 模块名 `models` 丢失，指向不存在的模块 | 改为 `f"{MODULE_MAP[head]}.{head}{tail}"` |

### 5.2 用户点名的三处核对结果

- **sys.modules 垫片 / 动态 import** ✅ 安全：工具只匹配行首静态 `from X`/`import X`，`importlib.import_module(mod_name)`（adapters/__init__.py:17）、`sys.modules[tool_name]`（loader.py:42）、`__import__("importlib")`（validator.py:87）、字符串路径字面量都不碰。
- **commander/dispatcher/models/adapters 相对导入** ⚠️ **真雷，已修**：`dispatcher/executor.py` 的 `from ..codegen`/`..trace`/`..experience_store`/`..loader`/`..commander.protocol` 因正则不支持前导点被跳过；重组后 `..` 语义变化会指向错误包。已加前导点捕获，统一转成绝对导入（`from paladin.core.codegen import ...`）。同包相对导入（`from .base import`、`from .protocol import`）保持不动。
- **simulation_benchmark.py 引用** ✅ 安全：全仓库仅 README/RESTRUCTURE_PLAN/REVIEW 三份文档提及，零代码 import；移动它只需同步 README 的运行命令。

### 5.3 真实 dry-run 结果（2026-12-17 归属拍板后二次修复，最终版）

```
共 94 处替换，涉及 20 个文件
  paladin.orchestration   16+    paladin.core        14+
  paladin.experience      12     paladin.gating       9
  ...
```

- 二次修复新增覆盖：全仓库 43 处 `from paladin.<旧路径>` 前缀导入（`paladin.models.cache`、`paladin.commander.protocol`、`paladin.codegen`、`paladin.validator`…）不改会在搬家后直接 `ModuleNotFoundError`，`app.py` 一 import 就会把 `import paladin` 拖挂；`adapters/__init__.py:6-8` 三条字符串动态路径 `"paladin.adapters.deepseek.DeepSeekAdapter"` 同步改为 `"paladin.orchestration.adapters.deepseek.DeepSeekAdapter"`（否则 `AdapterFactory.create` 运行时 import 失败）。
- 27+ 个唯一改写目标静态对账全部可定位、**零悬空引用**。
- **更正**：`paladin_adapter.py:12` 的 `from paladin_adapter import PaladinAdapter` 位于模块 docstring 的用法示例中，**不是可执行 import、不存在循环自导入**；工具把它同步成 `from paladin.integrations.paladin_adapter import PaladinAdapter` 仅更新文档示例，无运行影响，**无需清理**。
- **模拟落地验证**：在仓库副本按新归属搬 40 个模块 → `rewrite_imports.py --apply`（94 处）→ `pytest`：**8 passed**；`import paladin` 正常，`__all__` 10 个符号齐全。

### 5.4 归属表（以 `__init__.py` 公开声明为准）

被 `from paladin.X import` 顶层声明的 5 个模块留 `paladin/` 顶层：`app`、`semantic_search`、`experience_graph`、`experience_store`、`strategy_optimizer`（+ `cli`、`config`）；其余按职责分层——core / orchestration / gating / experience / integrations；benchmark 脚本去 `benchmarks/`。**注意**：这与原 RESTRUCTURE_PLAN 把 experience_* 全塞 `paladin/experience/` 的方案不同，为的是保住 `__init__.py` 里 `from paladin.experience_store import ExperienceStore` 这条公开 API 契约。经代码核对模块总数为 **40 个**（36 个根 `.py` 去掉 `__init__.py` + 4 个子包目录），此前说 38 个少算 2 个。

### 5.5 落地前状态（已处理）

- `docs/RESTRUCTURE_PLAN.md` 已按新版 40 模块归属表同步（两份副本一致）。
- 根目录 `__init__.py` 已改为相对导入 `from .X import`，搬家后作为 `paladin/__init__.py` 生效。
- `migration-kit/tests/test_experience_store.py` 已改为 `paladin.experience_store`（三处：docstring + `importlib` + import）。
- 完整执行步骤见 `docs/STAGE2_CHECKLIST.md`（4 次提交 + 验收命令 + 遗留项）。
