#!/usr/bin/env python3
"""
cli.py — Paladin 脚手架 CLI

用法：
    paladin init my_project     # 创建新项目
    paladin --help              # 查看帮助
"""
import os, sys, shutil, argparse, json
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent

_TEMPLATE = {
    "app.py": '''"""
my_project — AI-Native 应用
Powered by Paladin
"""
from paladin import AIApp

app = AIApp()

if __name__ == "__main__":
    app.run()
''',
    "commander/__init__.py": '"""commander — 指挥官层（由 Paladin 生成）"""\n',
    "dispatcher/__init__.py": '"""dispatcher — 调度官层（由 Paladin 生成）"""\n',
    "models/cache.py": '"""cache — 模型缓存（由 Paladin 生成）"""\nfrom paladin.models.cache import cache\n',
    "models/router.py": '"""router — 模型路由（由 Paladin 生成）"""\nfrom paladin.models.router import ModelRouter\nrouter = ModelRouter()\n',
    "models/watch.py": '"""watch — 成本监控（由 Paladin 生成）"""\nfrom paladin.models.watch import CostWatch\nwatch = CostWatch()\n',
    "adapters/deepseek.py": '"""DeepSeek adapter（由 Paladin 生成）"""\nfrom paladin.adapters.deepseek import DeepSeekAdapter\nadapter = DeepSeekAdapter()\n',
    "README.md": '''# {name}

AI-Native 应用 — 由 Paladin 生成。

```bash
python app.py
```
''',
}


def init_project(name: str):
    base = Path.cwd() / name
    if base.exists():
        print(f"❌ 目录 '{name}' 已存在")
        return False

    print(f"🚀 创建 Paladin 项目: {name}")
    for rel_path, content in _TEMPLATE.items():
        fp = base / rel_path
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content.format(name=name), encoding="utf-8")
    print(f"   [OK]  已生成 {len(_TEMPLATE)} 个文件")
    print(f"\n👉 cd {name} && python app.py")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Paladin — AI-Native 脚手架")
    sub = parser.add_subparsers(dest="command")
    init_cmd = sub.add_parser("init", help="初始化新项目")
    init_cmd.add_argument("name", help="项目名称")
    demo_cmd = sub.add_parser("demo", help="运行内置演示场景，展示自主编排能力（零依赖终端可视化）")
    opt_cmd = sub.add_parser("optimize", help="生成策略优化报告")
    opt_cmd.add_argument("--apply", action="store_true", help="将洞察应用到codegen模板")
    opt_cmd.add_argument("--store", default="experience_store", help="经验库路径")
    run_cmd = sub.add_parser("run", help="执行自然语言任务（Planner→Executor→Store）")
    run_cmd.add_argument("prompt", nargs="+", help="任务描述")
    run_cmd.add_argument("--max-iterations", type=int, default=3, help="最大迭代轮次")
    run_cmd.add_argument("--mock", action="store_true", help="使用内置mock后端(不需要API密钥)")
    run_cmd.add_argument("--quiet", action="store_true", help="简约输出，只显示最终结果")
    run_cmd.add_argument("--verbose", action="store_true", help="详细输出，显示所有中间状态（默认模式）")
    demo_cmd.add_argument("--config", type=str, default=None,
                          help="指定 paladin.toml 配置文件路径（默认: 项目根目录）")
    demo_cmd.add_argument("--auto", action="store_true",
                          help="自动播放模式，跳过 Enter 等待")
    mig_cmd = sub.add_parser(
        "migrate-experience",
        help="离线迁移 v1 经验记录到 Schema v2（默认 dry-run，不改盘）",
    )
    mig_cmd.add_argument("store_dir", help="经验库目录")
    mig_cmd.add_argument("--apply", action="store_true", help="真正写盘（先写 .v1.bak 备份再原地升级）")
    seed_cmd = sub.add_parser(
        "seed-examples",
        help="写入 4 条防幻觉种子胶囊（幂等；需 PALADIN_CAPSULE_DIR 或 --store）",
    )
    seed_cmd.add_argument("--store", default="~/.paladin/capsules", help="胶囊库目录")
    log_cmd = sub.add_parser(
        "verify-log",
        help="回看核验轨迹（~/.paladin/verify-trace.jsonl，可用 PALADIN_VERIFY_TRACE 覆盖）",
    )
    log_cmd.add_argument("--last", type=int, default=20, help="只看最近 N 条（默认 20）")
    log_cmd.add_argument("--path", default=None, help="轨迹文件路径（覆盖环境变量）")
    log_cmd.add_argument("--json", action="store_true", dest="as_json", help="输出原始 JSON")
    fact_cmd = sub.add_parser(
        "verify-fact",
        help="核验一条事实断言并输出证据卡（需 --text 与 --source/--source-file）",
    )
    fact_cmd.add_argument("--text", required=True, help="待核验的断言")
    fact_cmd.add_argument("--source", default=None, help="来源文本")
    fact_cmd.add_argument("--source-file", default=None, help="来源文件路径")
    fact_cmd.add_argument("--source-ref", default=None, help="来源出处（URL / 文档名）")
    fact_cmd.add_argument("--as-of", default=None, help="来源时间点")
    fact_cmd.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON 而非证据卡")
    research_cmd = sub.add_parser(
        "verify-research",
        help="检索增强核验：喂入来源 JSON（可由 tdoc_sources.py 产出）或本地文件目录 → 证据卡",
    )
    research_cmd.add_argument("--text", required=True, help="待核验的事实断言")
    research_cmd.add_argument(
        "--sources-json", default=None,
        help='来源 JSON：文件路径或内联字符串，形如 {"sources":[{"text":..,"ref":..}]}（与 --local-dir 二选一）',
    )
    research_cmd.add_argument(
        "--local-dir", action="append", default=None,
        help="本地文件事实源目录（可多次指定）：从目录内文本文件检索来源（零依赖、无需票据）",
    )
    research_cmd.add_argument("--limit", type=int, default=3, help="最多使用几条来源")
    research_cmd.add_argument("--as-of", default=None, help="来源时间点（覆盖来源自带 as_of）")
    research_cmd.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON 而非证据卡")

    args = parser.parse_args(argv)
    if args.command == "init":
        init_project(args.name)
    elif args.command == "migrate-experience":
        from paladin.experience.migration import migrate_record_files

        target = Path(args.store_dir)
        if not target.is_dir():
            print(f"experience store directory not found: {target}")
            return 2
        v1, v2, written = migrate_record_files(target, apply=args.apply)
        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"[{mode}] dir={target}")
        print(f"  v1 records to migrate : {v1}")
        print(f"  v2 records untouched  : {v2}")
        if args.apply:
            print(f"  files rewritten       : {len(written)} -> {', '.join(written) if written else '(none)'}")
            if written:
                print("  backups               : *.json.v1.bak (same dir)")
        else:
            print("  nothing written. re-run with --apply to migrate.")
        return 0
    elif args.command == "seed-examples":
        from paladin.experience.seed_examples import seed_anti_hallucination
        from paladin.experience.store import CapsuleStore

        store = CapsuleStore(Path(args.store).expanduser())
        rows = seed_anti_hallucination(store)
        print(f"store={store.path}")
        for row in rows:
            mark = "NEW" if row["created"] else "SKIP"
            print(f"  [{mark}] {row['capsule_id']}  status={row['status']}  {row['trigger_pattern'][:48]}")
        return 0
    elif args.command == "verify-fact":
        from paladin.verification import verify_claim, evidence_card

        source = args.source
        if args.source_file:
            try:
                source = Path(args.source_file).expanduser().read_text(encoding="utf-8")
            except OSError as e:
                print(f"cannot read source file: {e}", file=sys.stderr)
                return 2
        claim = {
            "kind": "source_grounded",
            "text": args.text,
            "source_text": source or "",
        }
        if args.source_ref:
            claim["source_ref"] = args.source_ref
        if args.as_of:
            claim["as_of"] = args.as_of
        result = verify_claim(claim, root=Path.cwd())
        if args.as_json:
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(evidence_card.render(result))
        return 0 if result.passed else 1
    elif args.command == "verify-research":
        from paladin.verification import research_claim, evidence_card, LocalFileSource

        if not args.sources_json and not args.local_dir:
            print("error: provide --sources-json or --local-dir", file=sys.stderr)
            return 2

        if args.local_dir:
            retriever = LocalFileSource(args.local_dir)
        else:
            raw = args.sources_json
            if not raw.startswith("{"):
                try:
                    raw = Path(raw).expanduser().read_text(encoding="utf-8")
                except OSError as e:
                    print(f"cannot read sources json: {e}", file=sys.stderr)
                    return 2
            try:
                sources = json.loads(raw)
            except json.JSONDecodeError as e:
                print(f"bad sources json: {e}", file=sys.stderr)
                return 2
            if isinstance(sources, dict):
                sources = sources.get("sources", sources)

            def retriever(query, limit):
                if isinstance(sources, list):
                    return sources[:limit]
                return []

        result = research_claim(
            args.text, retriever, root=Path.cwd(), limit=args.limit, as_of=args.as_of
        )
        if args.as_json:
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(evidence_card.render(result))
        return 0 if result.passed else 1
    elif args.command == "verify-log":
        from paladin.verification.trace_log import read_last, read_stats, trace_path
        from pathlib import Path as _Path

        tp = _Path(args.path).expanduser() if args.path else None
        path = trace_path(tp)
        rows = read_last(args.last, path=tp)
        if args.as_json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return 0
        stats = read_stats(path=tp)
        print(f"trace: {path}")
        if not rows:
            print("  (no records yet — 跑一次 verify_code / verify_imports.py 即会留痕)")
            return 0
        print(f"  {'TIME':19} {'VERDICT':11} {'FIX':10} {'VIOL':>4}  VERIFIER / SUBJECT")
        for r in rows:
            ts = str(r.get("ts", ""))[11:19] or str(r.get("ts", ""))[:19]
            verdict = str(r.get("verdict", "?"))
            fix = str(r.get("fix_state", ""))
            print(f"  {ts:19} {verdict:11} {fix:10} {int(r.get('violations', 0)):>4}  "
                  f"{r.get('verifier', '?')} / {r.get('subject', '?')}")
        print(f"  total={stats['total']}  verified={stats['verified']}  unverified={stats['unverified']}  "
              f"blocked={stats['blocked']}  after_fix={stats['after_fix']}")
        return 0
    elif args.command == "demo":
        from paladin.config import load_config
        from paladin.app import Paladin

        cfg = load_config(args.config)
        # CLI --auto 覆盖配置文件中的 auto_mode
        auto = args.auto or cfg.demo.auto_mode
        Paladin.demo(auto=auto)
    elif args.command == "optimize":
        sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
        from paladin.strategy_optimizer import StrategyOptimizer
        opt = StrategyOptimizer(store_path=args.store)
        report = opt.analyze()
        print(report.summary)
        print()
        for ins in report.insights:
            print(f"[{ins.category}] {ins.title}")
            print(f"  {ins.description}")
            if ins.evidence:
                for ev in ins.evidence[:3]:
                    print(f"  - {ev}")
            print(f"  建议: {ins.recommendation}")
            print()
    elif args.command == "run":
        import time
        sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
        from paladin.config import load_config
        from paladin.app import Paladin
        
        prompt = " ".join(args.prompt)
        if not args.quiet:
            print(f"[.]  Planning... ({prompt[:50]})")
            start = time.time()
        
        cfg = load_config(None)
        if args.mock:
            cfg.planner.backend = "mock"
        paladin = Paladin(config=cfg)
        result = paladin.run(query=prompt, max_iterations=args.max_iterations)
        
        elapsed = time.time() - start
        if args.quiet:
            print(result)
        else:
            print(f"[OK]  完成 ({elapsed:.1f}s)")
            print(f"━━━━━━━━━━━━━━━━━━━━━")
            print(result)
    else:
        parser.print_help()


if __name__ == "__main__":
    sys.exit(main())
