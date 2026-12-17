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
