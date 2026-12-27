"""Non-interactive CLI. Planning is automatic, tool grants are explicit per invocation."""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import math
from itertools import islice
from pathlib import Path
from typing import get_args

from deep_coder.agent.acceptance import FILE_TOOLS
from deep_coder.agent.orchestrator import Orchestrator
from deep_coder.client import BudgetExceeded, DeepSeekClient
from deep_coder.config import Config, RoutingMode
from deep_coder.reporting import history, measured, metrics, summarize, table
from deep_coder.tools.base import create_default_registry

EXIT = {
    "completed": 0,
    "failed": 1,
    "config_error": 2,
    "budget": 3,
    "timeout": 4,
    "unverified": 5,
    "approval_required": 6,
    "interrupted": 130,
}


def changes(registry):
    paths = []
    counts = {"+": 0, "-": 0}
    for path, before, after in registry.snapshots.get_diffs():
        paths.append(Path(path).relative_to(registry.root).as_posix())
        diff = difflib.unified_diff(
            (before or "").splitlines(True), (after or "").splitlines(True), n=0
        )
        for line in islice(diff, 2, None):
            if line[0] in counts:
                counts[line[0]] += 1
    return dict(
        files_modified=len(paths), files=paths, insertions=counts["+"], deletions=counts["-"]
    )


async def run_task(args, cfg):
    if args.mode:
        cfg.agent.routing_mode = args.mode
    if args.budget is not None:
        cfg.agent.budget_cny = min(args.budget, cfg.agent.budget_cny or args.budget)
    # A global interactive "auto" preference must not grant unattended execution.
    if cfg.approval_policy == "auto":
        cfg.approval_policy = "on-request"
    cfg.shell_rules = cfg.shell_rules.model_copy(update={"allow": []})
    cfg.web_allowed = cfg.documents_allowed = False
    cfg.shell_allowed &= bool(args.allow_shell or args.verify)
    if args.verify:
        cfg.agent.verify_command = args.verify.strip()

    allowed = set(FILE_TOOLS) if args.allow_write else set()
    if args.allow_shell:
        allowed.add("exec_shell")

    async def approve(name, arguments):
        if name == "exec_shell":
            params = json.loads(arguments)
            if cfg.shell_rules.decide(params.get("command"), params.get("cwd", ".")) == "ask":
                return False
        return cfg.approval_policy == "on-request" and name in allowed

    async def plan(*_):
        return "yes"

    client = DeepSeekClient(cfg)
    registry = create_default_registry()
    agent = Orchestrator(client, cfg, registry, persist=True, terminal=False)
    agent.set_cwd(str(Path.cwd()))
    registry.hidden_tools = {
        tool.name
        for tool in registry.list_tools()
        if not tool.is_read_only and tool.name not in allowed
    }
    if args.verify and cfg.approval_policy == "on-request":
        agent.authorized_check = args.verify.strip()
    agent.set_approve_handler(approve)
    agent.set_plan_approval_handler(plan)
    parts = []

    async def emit(text):
        parts.append(text)

    async def execute():
        if not args.resume:
            return await agent.process(args.task, on_token=emit)
        message = await agent.workspace_command("/restore", args.resume, emit)
        if not (agent.loaded_complete and args.verify):
            return message
        # The saved verdict applies to an earlier command and filesystem state.
        # This is an explicit new check only, never another model request.
        agent.last_check = None
        try:
            agent.last_check, evidence = await agent.check_workspace()
        except PermissionError as exc:
            agent.last_denied = True
            return str(exc)
        return evidence

    try:
        with measured(agent, "exec") as row:
            result = await asyncio.wait_for(execute(), args.timeout)
    except BudgetExceeded as exc:
        result = str(exc)
    except asyncio.TimeoutError:
        result = "执行超时，已取消后续操作。"
    except Exception as exc:
        # External libraries may include credentials or request bodies in exceptions.
        result = f"请求失败（{type(exc).__name__}）"
        if args.resume and isinstance(exc, ValueError):
            result = str(exc)
    finally:
        await client.aclose()
    text = "".join(parts) or result or ""
    if cfg.model.api_key:
        text = text.replace(cfg.model.api_key, "[REDACTED]")
    return dict(
        status=row["status"],
        reported=row["reported"],
        verified=row["passed"],
        model_strategy=row["variant"],
        duration_seconds=row["seconds"],
        cost_cny=row["cost_cny"],
        checkpoint_id=agent.last_run_id,
        failure_code=row["failure_code"],
        rounds=agent.last_rounds,
        task_outcomes=agent.last_task_outcomes,
        merged_tasks=agent.last_merged_tasks,
        followups=agent.last_followups,
        cached=agent.loaded_complete,
        message=text,
        changes=changes(registry),
        usage={k: v for k, v in row.items() if k.endswith(("_tokens", "requests"))},
        history_saved=not agent.loaded_complete and not row.get("history_error", False),
    )


def stats(argv):
    parser = argparse.ArgumentParser(prog="deep-coder stats", allow_abbrev=False)
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument("--days", type=int, help="最近 N 天")
    origin.add_argument("--report", type=Path, help="从已有评测 JSON 重新汇总")
    parser.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    args = parser.parse_args(argv)
    if args.days is not None and args.days <= 0:
        parser.error("days 必须大于 0")
    try:
        rows = (
            json.loads(args.report.read_text(encoding="utf-8"))["trials"]
            if args.report
            else history(args.days)
        )
        aggregate = metrics(rows)
        summary = summarize(rows)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"统计文件无效或不可读（{type(exc).__name__}）")
    if args.format == "json":
        print(json.dumps(dict(total=aggregate, summary=summary), ensure_ascii=False, indent=2))
    elif args.format == "markdown":
        print(table(summary))
    elif rows:
        print(table({**summary, "总计": aggregate}, markdown=False))
        print(
            f"未独立判分 {aggregate['unverified']} · 预算中断 {aggregate['budget_stops']} · "
            f"超时 {aggregate['timeouts']} · 费用为人民币估算"
        )
    else:
        print("暂无执行记录。")
    return 0


def main(argv):
    if argv[0] == "stats":
        return stats(argv[1:])
    parser = argparse.ArgumentParser(prog="deep-coder exec", allow_abbrev=False)
    request = parser.add_mutually_exclusive_group(required=True)
    request.add_argument("task", nargs="?", help="直接执行的任务")
    request.add_argument("--resume", metavar="ID", help="恢复当前工作区的任务")
    parser.add_argument("--mode", choices=get_args(RoutingMode))
    parser.add_argument("--budget", type=float, help="本次调用的人民币软预算")
    parser.add_argument("--timeout", type=float, default=300, help="总超时秒数")
    parser.add_argument("--output", choices=("text", "json"), default="text")
    parser.add_argument("--allow-write", action="store_true", help="允许工作区原生文件修改")
    parser.add_argument("--allow-shell", action="store_true", help="允许模型以当前用户执行命令")
    parser.add_argument("--verify", help="授权指定的独立验收命令")
    args = parser.parse_args(argv[1:])
    if any(x is not None and (not math.isfinite(x) or x <= 0) for x in (args.timeout, args.budget)):
        parser.error("预算和超时必须是有限正数")
    if any(x is not None and not x.strip() for x in (args.task, args.resume, args.verify)):
        parser.error("任务、检查点和验收命令不能为空")
    try:
        cfg = Config.load()
        if not cfg.has_api_key:
            result = dict(status="config_error", message="未配置 DeepSeek 密钥。")
        else:
            result = asyncio.run(run_task(args, cfg))
    except (OSError, ValueError) as exc:
        result = dict(status="config_error", message=f"配置无效（{type(exc).__name__}）")
    except KeyboardInterrupt:
        result = dict(status="interrupted", message="执行已中断。")
    code = EXIT[result["status"]]
    if args.output == "json":
        print(json.dumps({**result, "exit_code": code}, ensure_ascii=False))
    else:
        print(result["message"])
        if "usage" in result:
            print(
                f"{result['status']} · ¥{result['cost_cny']:.6f} · "
                f"{result['duration_seconds']:.2f}s · 检查点 {result['checkpoint_id'] or '—'}"
            )
    return code
