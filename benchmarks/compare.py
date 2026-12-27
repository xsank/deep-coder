"""Compare DeepSeek role assignments on small, isolated file-edit tasks.

The default replay uses fixed responses and never calls a model. With --live, only
the fixture files and prompts are sent to DeepSeek. The real suite tests generated
edits only in isolated Docker containers.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import multiprocessing
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

from deep_coder.agent.orchestrator import Orchestrator
from deep_coder.agent.routing import _FILES, FLASH, PRO, Route, choose_route
from deep_coder.client import COST_PER_MILLION, BudgetExceeded, DeepSeekClient
from deep_coder.config import DEFAULT_BASE_URL, Config
from deep_coder.repo_map import RepositoryContext
from deep_coder.reporting import counters, summarize, table
from deep_coder.tools.base import ToolRegistry
from deep_coder.tools.file_ops import EditFileTool, ReadFileTool, WriteFileTool

if __package__:
    from . import batch, locate, patches, regressions
else:
    import batch
    import locate
    import patches
    import regressions

VARIANTS = {
    "flash": (FLASH, FLASH, 1),
    "pro": (PRO, PRO, 1),
    "mixed": (PRO, FLASH, 1),
    "parallel": (PRO, FLASH, 5),
    "auto": (None, None, 5),
}
# Each case has exact edit instructions. Compare parsed source independently of whitespace.
CASES = {
    "single": (
        "把 sub 的加法改成减法。",
        {
            "maths.py": ("def sub(a, b): return a + b", "def sub(a, b): return a - b"),
        },
    ),
    "rename": (
        "把函数 norm 重命名为 normalize，同时更新调用方和 import。",
        {
            "util.py": ("def norm(s): return s.strip()", "def normalize(s): return s.strip()"),
            "app.py": (
                "from util import norm\nresult = norm(' x ')",
                "from util import normalize\nresult = normalize(' x ')",
            ),
        },
    ),
    "independent": (
        "独立修改三个常量，分别设置超时为 30、重试为 2、语言为 zh-CN。",
        {
            "api.py": ("TIMEOUT = 3", "TIMEOUT = 30"),
            "retry.py": ("RETRIES = 0", "RETRIES = 2"),
            "ui.py": ("LANG = 'en'", "LANG = 'zh-CN'"),
        },
    ),
}


SUITES = {"real": regressions.CASES, "smoke": CASES, "locate": locate.CASES}


def replay(files, case):
    ticks = chr(96) * 3

    async def respond(messages, model_role, **kwargs):
        if not kwargs.get("tools"):
            if "Runtime evidence:" in messages[-1]["content"]:
                return {"content": '{"status":"complete","report":"Done"}'}
            tasks = [
                {
                    "id": f"task{i}",
                    "description": name,
                    "tools_needed": ["read_file", "edit_file"],
                    "depends_on": ["task0"] if case == "rename" and i else [],
                }
                for i, name in enumerate(files)
            ]
            return {
                "content": ticks
                + "json\n"
                + json.dumps({"plan": case, "tasks": tasks})
                + "\n"
                + ticks
            }
        if messages[-1]["role"] == "tool":
            return {"content": "Updated"}
        assigned = set(_FILES.findall(messages[-1]["content"]))
        names = [n for n in files if len(files) == 1 or n in assigned]
        if not names:
            raise ValueError("Replay task has no assigned file")
        return {
            "tool_calls": [
                {
                    "id": f"edit-{i}",
                    "type": "function",
                    "function": {
                        "name": "edit_file",
                        "arguments": json.dumps(
                            {
                                "file_path": name,
                                "old_string": files[name][0],
                                "new_string": files[name][1],
                            }
                        ),
                    },
                }
                for i, name in enumerate(names)
            ]
        }

    return respond


async def trial(case, variant, args):
    prompt, files = SUITES[args.suite][case]
    blind = args.suite == "locate"
    targets = {k: pair for k, pair in files.items() if pair[0] != pair[1]}
    planner, executor, workers = VARIANTS[variant]
    cfg = Config(shell_allowed=False, approval_policy="auto")
    cfg.agent.max_workers = workers

    def router(request, mode):
        if variant == "auto":
            return choose_route(request, mode)
        # Freeze the role assignment and suppress adaptive shortcuts and escalation.
        return Route("fixed", planner, executor, planner, "固定对照")

    cfg.agent.budget_cny = args.budget
    if args.live:
        cfg.model = cfg.model.model_copy(update=args.models)
        cfg.model.api_key = args.api_key
        cfg.agent.off_peak_dates = args.off_peak_dates
    client = DeepSeekClient(cfg)
    if not args.live:
        client.collect_stream = replay(targets if blind else files, case)
    registry = ToolRegistry()
    for tool in (ReadFileTool(), EditFileTool(), WriteFileTool()):
        registry.register(tool)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name, (original, _) in files.items():
            (root / name).write_bytes((original + "\n").encode())
        request = prompt + " 仅修改指定内容，无需测试。"
        if blind:
            # Measure retrieval separately from the scripted or live planner.
            index = RepositoryContext(root)
            index.refresh(False)
            hit = index.locate(prompt)
        else:
            request += "文件为 " + ", ".join(files)
        agent = Orchestrator(client, cfg, registry, router=router, terminal=False)
        agent.set_cwd(folder)
        # No global/store, project notes or previous conversation in a benchmark.
        agent._prompt_cache_loaded = True
        agent._cached_coder_md = agent._cached_memories = ""
        start = time.monotonic()
        error = None
        try:
            await asyncio.wait_for(
                agent.process(request),
                timeout=args.timeout,
            )
        except BudgetExceeded:
            error = "budget"
        except Exception as exc:
            error = type(exc).__name__
        finally:
            await client.aclose()
        elapsed = time.monotonic() - start
        if agent.last_timed_out and not error and agent.last_status != "complete":
            error = "TimeoutError"
        usage = counters(client.usage)
        row = dict(
            case=case,
            variant=variant,
            route=agent.route_summary(),
            rounds=agent.last_rounds,
            failure_code=(
                "timeout"
                if error == "TimeoutError"
                else "budget"
                if error == "budget"
                else agent.last_failure_code or ("request_failed" if error else None)
            ),
            task_outcomes=agent.last_task_outcomes,
            merged_tasks=agent.last_merged_tasks,
            followups=agent.last_followups,
            review_repairs=agent.last_review_repairs,
            agent_status=agent.last_status,
            budget_reached=(client.usage.total_cost >= args.budget) if args.live else None,
            net_changes=[Path(path).name for path, _, _ in registry.snapshots.get_diffs()],
            reported=agent.last_status == "complete",
            seconds=round(elapsed, 4),
            error=error,
            **{k: v if args.live else None for k, v in usage.items()},
        )
        if blind:
            row["localization"] = {
                "symbol_hit": bool(hit and hit[0] in targets),
                "exact_files": set(row["net_changes"]) == set(targets),
            }
        return row, patches.capture(root, files)


def _run_one(job):
    case, variant, repeat, args = job
    row, patch = asyncio.run(trial(case, variant, args))
    row["repeat"] = repeat
    return row, patch


def jobs(args):
    for repeat in range(args.repeat):
        for n, case in enumerate(args.cases):
            offset = (n + repeat) % len(args.variants)
            for variant in args.variants[offset:] + args.variants[:offset]:
                yield f"{case}-{variant}-{repeat + 1}", (case, variant, repeat + 1, args)


def preflight(cases, docker):
    for case, (_, files) in cases.items():
        for i in (0, 1):
            code = {k: pair[i] for k, pair in files.items()}
            verifier = locate if case in locate.CASES else regressions
            if verifier.verify(case, code, docker=docker) != bool(i):
                raise ValueError(f"评测前置检查失败 {case}，请检查初始代码、参考实现与运行环境")


def judge(row, patch, files, args):
    start = time.monotonic()
    docker = args.docker or args.live or bool(args.regrade)
    case = row["case"]
    if args.suite == "locate":
        passed = locate.verify(case, patches.restore(files, patch), docker=docker)
    else:
        passed = patches.grade(case, files, patch, real=args.suite == "real", docker=docker)
    return dict(
        row,
        passed=passed,
        false_complete=row["reported"] and not passed,
        grading_seconds=round(time.monotonic() - start, 4),
    )


def schedule(pending, ledger, slots, amount, finish):
    """Reserve a full per-trial ceiling in the parent before submitting any work."""
    if not pending:
        return
    if slots == 1:
        for key, job in pending.items():
            if not ledger.reserve(key, amount):
                break
            finish(key, *_run_one(job))
        return
    with ProcessPoolExecutor(slots, mp_context=multiprocessing.get_context("spawn")) as pool:
        active = {}
        queue = iter(pending)
        key = next(queue, None)
        try:
            while key or active:
                while key and len(active) < slots and ledger.reserve(key, amount):
                    active[pool.submit(_run_one, pending[key])] = key
                    key = next(queue, None)
                if not active:
                    break
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    finish(active.pop(future), *future.result())
        finally:
            # A verifier failure must not throw away other paid results already
            # in flight. Keep their patches pending for the next --resume.
            if active:
                wait(active)
                for future, name in active.items():
                    if not future.cancelled() and future.exception() is None:
                        ledger.stage(name, *future.result())


def report(args, config, ledger, results, new_cost):
    pending = len(args.cases) * len(args.variants) * args.repeat - len(results)
    return dict(
        run_id=args.name,
        mode="live" if args.live else "replay",
        suite=args.suite,
        jobs=args.jobs,
        verifier=config["verifier"],
        regraded=bool(args.regrade),
        budget_per_trial=args.budget if args.live else None,
        total_budget=ledger.limit,
        spent_cny=ledger.spent,
        new_cost_cny=new_cost,
        uncertain_cny=ledger.state["uncertain"],
        pending=pending,
        cached=sum(r.get("cached", False) for r in results),
        config=config,
        summary=summarize(results),
        trials=results,
    )


def process(args, config, cases, ledger, cfg):
    tasks = dict(jobs(args))
    recorded = ledger.rows.keys() | ledger.pending.keys()
    if recorded - tasks.keys():
        raise ValueError("批次包含未知任务")

    def check_cases(keys):
        if keys and args.suite in ("locate", "real"):
            needed = {tasks[key][0] for key in keys}
            preflight(
                {k: v for k, v in cases.items() if k in needed}, config["verifier"] == "docker"
            )

    before = ledger.spent
    if args.regrade:
        rows = []
        check_cases(recorded)
        for key, (case, _, _, _) in tasks.items():
            row = ledger.rows.get(key) or ledger.pending.get(key)
            if row:
                patch = batch.read_patch(ledger.folder, key, row)
                rows.append(judge(row, patch, cases[case][1], args))
        if not rows:
            raise ValueError("此批次没有可供复评的记录")
        return report(args, config, ledger, rows, 0.0)

    # Never reuse a sample in an explicitly repeated experiment.
    use_cache = args.cache and args.repeat == 1
    base = {k: v for k, v in config.items() if k not in {"cases", "variants", "repeat"}}

    def cache_path(key):
        identity = batch.fingerprint([base, key])
        return args.runs_dir / "cache" / (identity + ".json"), identity

    pending = {}
    hits = {}
    for key, job in tasks.items():
        if key in recorded:
            continue
        hit = batch.cached(*cache_path(key)) if use_cache else None
        if hit:
            hits[key] = hit
        else:
            pending[key] = job
    amount = args.budget if args.live else 0
    if args.dry_run:
        return dict(
            run_id=args.name,
            dry_run=True,
            live=args.live,
            docker_ready=(bool(config["image"]) if config["verifier"] == "docker" else None),
            total=len(tasks),
            finished=len(ledger.rows),
            cached=len(hits),
            awaiting_grade=len(ledger.pending),
            pending=len(pending),
            budget_per_trial=amount,
            total_budget=ledger.limit,
            spent_cny=ledger.spent,
            uncertain_cny=ledger.state["uncertain"],
            remaining_cny=(
                max(0, ledger.limit - ledger.committed) if ledger.limit is not None else None
            ),
            pending_ceiling_cny=amount * len(pending),
        )

    if not ledger.can_reserve(amount):
        pending.clear()
    if args.live and pending:
        if not cfg.has_api_key or cfg.model.base_url.rstrip("/") not in (
            DEFAULT_BASE_URL,
            DEFAULT_BASE_URL + "/v1",
        ):
            raise ValueError("请配置 DeepSeek 官方地址与密钥后再执行 --live")
        args.api_key = cfg.model.api_key
    # Cache entries have already been graded. Persist the whole group once.
    for key, hit in hits.items():
        row = dict(hit["row"], cached=True)
        ledger.save_patch(key, row, hit["patch"])
        ledger.rows[key] = row
    ledger.flush()
    check_cases(pending.keys() | ledger.pending.keys())

    def finish(key, row, patch):
        if key not in ledger.pending:
            ledger.stage(key, row, patch)
        row = judge(row, patch, cases[row["case"]][1], args)
        ledger.finish(key, row)
        if use_cache and not row["error"] and patch is not None:
            batch.cache_result(*cache_path(key), row, patch)
        if args.live:
            print(json.dumps(row, ensure_ascii=False), file=sys.stderr, flush=True)

    for key, row in list(ledger.pending.items()):
        finish(key, row, batch.read_patch(ledger.folder, key, row))
    schedule(pending, ledger, args.jobs, amount, finish)
    rows = [ledger.rows[key] for key in tasks if key in ledger.rows]
    return report(args, config, ledger, rows, round(ledger.spent - before, 10))


DEFAULTS = dict(
    suite="smoke",
    variants=list(VARIANTS),
    repeat=1,
    budget=1.0,
    timeout=240,
    docker=False,
    cases=None,
)


def prepare(args, old):
    resume = bool(args.resume or args.regrade)
    if args.regrade and (args.live or args.total_budget or args.cache or args.dry_run):
        raise ValueError("--regrade 只读取已保存的补丁，不接受付费、缓存或预算选项")
    if resume:
        if not args.regrade and not args.dry_run and args.live != old["live"]:
            raise ValueError("恢复付费批次必须显式提供 --live，离线批次不能转为付费")
        args.live = old["live"]
    if not resume and args.budget is None and args.total_budget is not None and args.live:
        args.budget = min(DEFAULTS["budget"], args.total_budget)
    for key, default in DEFAULTS.items():
        value = getattr(args, key)
        if resume and value is not None and value != old[key]:
            raise ValueError(f"恢复或复评时不得改变参数 {key}")
        if value is None:
            setattr(args, key, old.get(key, default))
    if (
        any(
            not math.isfinite(x) or x <= 0
            for x in [args.repeat, args.budget, args.timeout, args.total_budget or 1]
        )
        or args.total_budget == 0
    ):
        raise ValueError("预算、重复次数和超时必须是有限正数")
    source = SUITES[args.suite]
    if not args.cases:
        args.cases = list(source)
    if set(args.cases) - source.keys() or len(set(args.cases)) != len(args.cases):
        raise ValueError("题目不存在或重复")
    if len(set(args.variants)) != len(args.variants):
        raise ValueError("策略不能重复")
    cases = {name: source[name] for name in args.cases}
    baseline = batch.fingerprint(
        {k: [p, {n: v[0] for n, v in f.items()}] for k, (p, f) in source.items()}
    )
    docker = args.suite != "smoke" and (args.live or args.docker or args.regrade)
    verifier = "docker" if docker else ("ast" if args.suite == "smoke" else "reference-only")
    image = None
    if docker:
        tags = (
            [locate.IMAGES[case] for case in cases]
            if args.suite == "locate"
            else [regressions.IMAGE]
        )
        ids = {}
        for tag in tags:
            cmd = ["docker", "image", "inspect", tag, "--format", "{{.Id}}"]
            try:
                info = subprocess.run(cmd, text=True, capture_output=True, timeout=15)
                if info.returncode == 0 and info.stdout.strip():
                    ids[tag] = info.stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                if not args.dry_run:
                    raise
            if tag not in ids and not args.dry_run:
                raise ValueError(f"请先准备 Docker 本地镜像 {tag}")
        if ids.keys() == set(tags):
            image = ids if args.suite == "locate" else ids[regressions.IMAGE]
    if args.regrade:
        if old["baseline"] != baseline:
            raise ValueError("初始代码或题面不匹配，不能复评")
        return (
            dict(old, verifier=verifier, image=image, regrader=batch.implementation()),
            cases,
            None,
        )
    cfg = Config.load() if args.live else Config()
    if cfg.agent.budget_cny and args.live:
        args.budget = min(args.budget, cfg.agent.budget_cny)
    args.off_peak_dates = cfg.agent.off_peak_dates
    # Reproduce the configured model pair without copying any key or endpoints
    # into the report. The benchmark contacts the official endpoint only.
    args.models = cfg.model.model_dump(exclude={"api_key", "base_url"})
    if args.live and any(
        args.models[k] not in COST_PER_MILLION for k in ("flash_model", "pro_model")
    ):
        raise ValueError("当前模型缺少计价信息，无法执行预算评测")

    config = dict(
        **{k: getattr(args, k) for k in DEFAULTS},
        baseline=baseline,
        implementation=batch.implementation(),
        live=args.live,
        verifier=verifier,
        image=image,
        off_peak_dates=args.off_peak_dates,
        models=args.models,
    )
    return config, cases, cfg


def run(args):
    args.name = args.resume or args.regrade or args.run_id or "run-" + uuid.uuid4().hex[:12]
    folder = batch.run_directory(args.runs_dir, args.name)
    if (args.resume or args.regrade) and not (folder / "state.json").is_file():
        raise ValueError("找不到批次记录")
    with contextlib.nullcontext() if args.dry_run else batch.locked(folder):
        state = batch.load(folder / "state.json") if args.resume or args.regrade else None
        old = state["config"] if state is not None else {}
        config, cases, cfg = prepare(args, old)
        ledger = batch.Ledger(
            folder, old if args.regrade else config, args.total_budget, state=state
        )
        if not args.dry_run:
            print(f"批次 {args.name} · {folder}", file=sys.stderr, flush=True)
        data = process(args, config, cases, ledger, cfg)
        if not args.dry_run:
            name = "regrade" if args.regrade else "report"
            batch.save(folder / (name + ".json"), data)
            batch.atomic(folder / (name + ".md"), (table(data["summary"]) + "\n").encode())
    print(json.dumps(data, indent=2, ensure_ascii=False))
    if not args.dry_run:
        if data["pending"] and not args.regrade:
            print("预算不足以预留下一题，请提高 --total-budget 后 --resume", file=sys.stderr)
            return 3
        if not args.live and any(
            not r["passed"] or not r["reported"] or r["error"] for r in data["trials"]
        ):
            return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help="向 DeepSeek 发送评测题目并付费")
    parser.add_argument("--suite", choices=tuple(SUITES))
    parser.add_argument(
        "--docker", action="store_true", default=None, help="离线 real / locate 回放也使用 Docker"
    )
    parser.add_argument("--variants", nargs="+", choices=tuple(VARIANTS))
    parser.add_argument("--cases", nargs="+", help="只运行指定题目")
    parser.add_argument("--repeat", type=int)
    parser.add_argument("--budget", type=float, help="单题人民币软预算，默认 1 元")
    parser.add_argument("--total-budget", type=float, help="本批次人民币总预算，含历史支出")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=1)
    parser.add_argument("--timeout", type=int)
    parser.add_argument("--runs-dir", type=Path, default=Path.home() / ".deep-coder" / "benchmarks")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--run-id", help="新批次 ID")
    action.add_argument("--resume", help="从已保存的批次继续")
    action.add_argument("--regrade", help="只复评补丁，不调用模型")
    parser.add_argument("--cache", action="store_true", help="跨批次读写匹配的结果缓存")
    parser.add_argument("--dry-run", action="store_true", help="仅输出任务和预算预检")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
