"""Compare DeepSeek role assignments on small, isolated file-edit tasks.

The default replay uses fixed responses and never calls a model. With --live, only
the generated fixtures and prompts are sent to DeepSeek. No generated code is run.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import io
import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path

from deep_coder.agent.orchestrator import Orchestrator
from deep_coder.agent.routing import FLASH, PRO, Route, choose_route
from deep_coder.client import DeepSeekClient
from deep_coder.config import DEFAULT_BASE_URL, Config
from deep_coder.display import console
from deep_coder.tools.base import ToolRegistry
from deep_coder.tools.file_ops import EditFileTool, ReadFileTool, WriteFileTool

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


def matches(root, files):
    if {p.name for p in root.iterdir()} != set(files):
        return False
    try:
        return all(
            ast.dump(ast.parse((root / name).read_text(encoding="utf-8")))
            == ast.dump(ast.parse(goal))
            for name, (_, goal) in files.items()
        )
    except (OSError, SyntaxError, ValueError):
        return False


def replay(files, case):
    ticks = chr(96) * 3

    async def respond(messages, model_role, **kwargs):
        if not kwargs.get("tools"):
            if "Runtime evidence:" in messages[-1]["content"]:
                return {"content": ticks + 'json\n{"status":"complete"}\n' + ticks + "\nDone"}
            tasks = [
                {
                    "id": f"task{i}",
                    "description": name,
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
        name = next(iter(files)) if len(files) == 1 else messages[-1]["content"]
        old, new = files[name]
        return {
            "tool_calls": [
                {
                    "id": "edit",
                    "type": "function",
                    "function": {
                        "name": "edit_file",
                        "arguments": json.dumps(
                            {"file_path": name, "old_string": old, "new_string": new}
                        ),
                    },
                }
            ]
        }

    return respond


async def trial(case, variant, args):
    prompt, files = CASES[case]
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
        cfg.model.api_key = args.api_key
    client = DeepSeekClient(cfg)
    if not args.live:
        client.collect_stream = replay(files, case)
    registry = ToolRegistry()
    for tool in (ReadFileTool(), EditFileTool(), WriteFileTool()):
        registry.register(tool)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name, (original, _) in files.items():
            (root / name).write_text(original + "\n", encoding="utf-8")
        agent = Orchestrator(client, cfg, registry, router=router)
        agent.set_cwd(folder)
        # No global/store, project notes or previous conversation in a benchmark.
        agent._prompt_cache_loaded = True
        agent._cached_coder_md = agent._cached_memories = ""
        start = time.monotonic()
        error = None
        try:
            with console.capture(), contextlib.redirect_stdout(io.StringIO()):
                await asyncio.wait_for(
                    agent.process(prompt + " 仅修改指定内容，无需测试。文件为 " + ", ".join(files)),
                    timeout=args.timeout,
                )
        except Exception as exc:
            error = type(exc).__name__
        finally:
            await client.aclose()
        passed = matches(root, files)
        reported = agent.last_status == "complete"
        return dict(
            case=case,
            variant=variant,
            route=agent.route_summary(),
            passed=passed,
            reported=reported,
            false_complete=reported and not passed,
            seconds=round(time.monotonic() - start, 4),
            error=error,
            cost_cny=client.usage.total_cost if args.live else None,
            requests=client.usage.total_requests if args.live else None,
            estimated_requests=client.usage.estimated_requests if args.live else None,
        )


def summarize(rows):
    summary = {}
    for key in VARIANTS:
        items = [row for row in rows if row["variant"] == key]
        if not items:
            continue
        success = sum(i["passed"] for i in items)
        completed = sum(i["passed"] and i["reported"] for i in items)
        times = sorted(i["seconds"] for i in items)
        cost = sum(i["cost_cny"] for i in items) if items[0]["cost_cny"] is not None else None
        summary[key] = dict(
            runs=len(items),
            passed=success,
            completed=completed,
            pass_rate=success / len(items),
            reported=sum(i["reported"] for i in items),
            passed_unreported=sum(i["passed"] and not i["reported"] for i in items),
            false_complete=sum(i["false_complete"] for i in items),
            errors=sum(i["error"] is not None for i in items),
            p50=statistics.median(times),
            p95=times[math.ceil(len(times) * 0.95) - 1],
            total_cny=cost,
            requests=sum(i["requests"] for i in items) if cost is not None else None,
            cny_per_completed=cost / completed if cost is not None and completed else None,
            cny_per_pass=cost / success if cost is not None and success else None,
        )
    return summary


async def run(args):
    rows = []
    for _ in range(args.repeat):
        for case in CASES:
            for variant in args.variants:
                rows.append(await trial(case, variant, args))
                if args.live:
                    print(
                        case,
                        variant,
                        rows[-1]["passed"],
                        rows[-1]["cost_cny"],
                        file=sys.stderr,
                        flush=True,
                    )
    print(
        json.dumps(
            {"mode": "live" if args.live else "replay", "summary": summarize(rows), "trials": rows},
            indent=2,
            ensure_ascii=False,
        )
    )
    if not args.live and any(not r["passed"] or not r["reported"] or r["error"] for r in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="Send fixtures to DeepSeek, incurs costs"
    )
    parser.add_argument("--variants", nargs="+", choices=tuple(VARIANTS), default=list(VARIANTS))
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--budget", type=float, default=1.0, help="Soft limit per trial in CNY")
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args()
    if not math.isfinite(args.budget) or min(args.repeat, args.budget, args.timeout) <= 0:
        parser.error("repeat, budget and timeout must be positive")
    if args.live:
        cfg = Config.load()
        if not cfg.has_api_key or cfg.model.base_url.rstrip("/") not in (
            DEFAULT_BASE_URL,
            DEFAULT_BASE_URL + "/v1",
        ):
            parser.error("请配置 DeepSeek 官方地址与密钥后再执行 --live")
        args.api_key = cfg.model.api_key
        if cfg.agent.budget_cny:
            args.budget = min(args.budget, cfg.agent.budget_cny)
    asyncio.run(run(args))
