"""Local usage records and common metrics for real and replayed tasks."""

from __future__ import annotations

import asyncio
import json
import math
import os
import statistics
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from deep_coder.client import BudgetExceeded, UsageStats


def counters(usage: UsageStats) -> dict:
    return dict(
        cost_cny=usage.total_cost,
        requests=usage.total_requests,
        prompt_tokens=usage.total_prompt_tokens,
        output_tokens=usage.total_completion_tokens,
        cached_tokens=usage.cached_tokens,
        flash_requests=usage.flash_requests,
        pro_requests=usage.pro_requests,
        estimated_requests=usage.estimated_requests,
        unpriced_requests=usage.unpriced_requests,
    )


def _history() -> Path:
    return Path.home() / ".deep-coder" / "executions.jsonl"


def _append(row):
    path = _history()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.parent.is_symlink():
        raise OSError("统计路径不能为符号链接")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "ab", buffering=0) as stream:
        stream.write((json.dumps(row, allow_nan=False) + "\n").encode())


def history(days=None):
    cutoff = time.time() - days * 86400 if days else 0
    path = _history()
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if not line.endswith("\n"):
                continue
            row = json.loads(line)
            if row["timestamp"] >= cutoff:
                rows.append(row)
    return rows


@contextmanager
def measured(agent, source):
    """Account only the current turn, including failed requests and cancellation."""
    usage = getattr(agent.client, "usage", None)
    row = {}
    if not isinstance(usage, UsageStats):
        yield row
        return
    before = counters(usage)
    start = time.monotonic()
    status = None
    try:
        yield row
    except BudgetExceeded:
        status = "budget"
        raise
    except asyncio.TimeoutError:
        status = "timeout"
        raise
    except (KeyboardInterrupt, asyncio.CancelledError):
        status = "interrupted"
        raise
    except BaseException:
        status = "failed"
        raise
    finally:
        passed = agent.last_check
        reported = agent.last_status == "complete" and status is None
        if not status:
            if agent.last_denied or agent.last_status in ("rejected", "approval_required"):
                status = "approval_required"
            elif reported and passed:
                status = "completed"
            elif not reported and agent.last_timed_out:
                status = "timeout"
            else:
                status = "unverified"
        failure = agent.last_failure_code
        if status in ("budget", "timeout", "interrupted"):
            failure = status
        elif status == "approval_required":
            failure = failure or "denied"
        elif status == "failed":
            failure = failure or "request_failed"
        elif passed is False and reported:
            failure = "check_failed"
        row.update(
            {k: round(v - before[k], 10) for k, v in counters(usage).items()},
            failure_code=failure,
            timestamp=time.time(),
            source=source,
            variant=agent.config.agent.routing_mode,
            status=status,
            passed=passed,
            reported=reported,
            seconds=round(time.monotonic() - start, 4),
        )
        if not agent.loaded_complete:
            try:
                _append(row)
            except OSError:
                # Never repeat a paid action because writing local telemetry failed.
                row["history_error"] = True


def metrics(items):
    """Null verification is unknown. No measured price is different from zero."""
    n = len(items)
    graded = [i for i in items if i["passed"] is not None]
    successes = sum(bool(i["passed"]) for i in graded)
    delivered = sum(i["passed"] and i["reported"] for i in graded)
    false = sum(i["reported"] and not i["passed"] for i in graded)
    times = sorted(i["seconds"] for i in items)
    statuses = Counter(i.get("status") or i.get("agent_status") for i in items)
    priced = n and all(i["cost_cny"] is not None and not i.get("unpriced_requests") for i in items)
    total = math.fsum(i["cost_cny"] for i in items) if priced else None
    tokens = sum(i.get("prompt_tokens") or 0 for i in items)
    cached = sum(i.get("cached_tokens") or 0 for i in items)
    requests = sum(i.get("requests") or 0 for i in items)
    pro = sum(i.get("pro_requests") or 0 for i in items)
    # A single round may involve multiple writes. Require independent grading
    # and a net change. Do not infer first-round delivery from old reports.
    first_round = None
    if graded and all(isinstance(i.get("rounds"), list) for i in items):
        first_round = sum(
            1
            for i in graded
            if i["passed"]
            and i["reported"]
            and len(i["rounds"]) == 1
            and isinstance(i["rounds"][0], dict)
            and i["rounds"][0].get("net_files")
            and not i["rounds"][0].get("edit_gap")
        )
    reasons = stops = None
    if n and all(isinstance(i.get("followups"), list) for i in items):
        followups = [f for i in items for f in i["followups"]]
        reasons = dict(Counter(f["reason_code"] for f in followups))
        stops = sum(f["decision"] == "no_progress" for f in followups)
    diagnostics = {}
    if n and all(isinstance(i.get("rounds"), list) for i in items):
        rounds = [r for i in items for r in i["rounds"]]
        if rounds and all(
            isinstance(r, dict) and "file_issue" in r and isinstance(r.get("tool_errors"), dict)
            for r in rounds
        ):
            errors: Counter[str] = Counter()
            for r in rounds:
                errors.update(r["tool_errors"])
            if any("recovered_reads" in r for r in rounds):
                diagnostics["recovered_reads"] = sum(r.get("recovered_reads", 0) for r in rounds)
            diagnostics.update(
                file_issues=dict(Counter(r["file_issue"] for r in rounds if r["file_issue"])),
                tool_errors=dict(errors),
                repeated_tool_stops=sum(
                    r.get("failure_code") == "repeated_tool_error" for r in rounds
                ),
            )
    if n and all("failure_code" in item for item in items):
        diagnostics["failure_reasons"] = dict(
            Counter(item["failure_code"] for item in items if item["failure_code"])
        )
    if n and all(isinstance(item.get("task_outcomes"), list) for item in items):
        outcomes = [outcome for item in items for outcome in item["task_outcomes"]]
        diagnostics["task_failures"] = dict(
            Counter(t["failure_code"] for t in outcomes if t.get("failure_code"))
        )
        diagnostics["covered_tasks"] = sum(bool(t.get("coverage")) for t in outcomes)
        diagnostics["merged_tasks"] = sum(item.get("merged_tasks", 0) for item in items)
    localization = {}
    for key in ("symbol_hit", "exact_files"):
        values = [row.get("localization", {}).get(key) for row in items]
        if values and all(isinstance(value, bool) for value in values):
            localization[key + "_rate"] = sum(values) / n
    return dict(
        **localization,
        **diagnostics,
        runs=n,
        followup_reasons=reasons,
        no_progress_stops=stops,
        first_round_completed=first_round,
        first_round_completion_rate=first_round / n if first_round is not None else None,
        review_repairs=(
            sum(i["review_repairs"] for i in items)
            if n and all(isinstance(i.get("review_repairs"), int) for i in items)
            else None
        ),
        verified=len(graded),
        unverified=n - len(graded),
        passed=successes,
        completed=delivered,
        pass_rate=successes / len(graded) if graded else None,
        completion_rate=delivered / n if graded else None,
        reported=sum(i["reported"] for i in items),
        passed_unreported=successes - delivered,
        false_complete=false,
        false_complete_rate=false / len(graded) if graded else None,
        budget_stops=sum(i.get("error") == "budget" or i.get("status") == "budget" for i in items),
        timeouts=sum(
            i.get("error") == "TimeoutError" or i.get("status") == "timeout" for i in items
        ),
        errors=sum(
            bool(i.get("error"))
            or i.get("status") in {"failed", "interrupted", "budget", "timeout"}
            for i in items
        ),
        statuses={k: v for k, v in statuses.items() if k},
        p50=statistics.median(times) if n else None,
        p95=times[math.ceil(n * 0.95) - 1] if n else None,
        mean_seconds=statistics.mean(times) if n else None,
        total_cny=total,
        requests=requests if n and items[0].get("requests") is not None else None,
        mean_cny=total / n if priced else None,
        cny_per_completed=total / delivered if priced and delivered else None,
        cny_per_pass=total / successes if priced and successes else None,
        pro_requests=pro if requests else None,
        flash_requests=sum(i.get("flash_requests") or 0 for i in items) if requests else None,
        prompt_tokens=tokens if requests else None,
        output_tokens=sum(i.get("output_tokens") or 0 for i in items) if requests else None,
        cached_tokens=cached if requests else None,
        pro_request_rate=pro / requests if requests else None,
        cache_hit_rate=cached / tokens if tokens else None,
    )


def summarize(rows):
    return {
        key: metrics([r for r in rows if r["variant"] == key])
        for key in dict.fromkeys(r["variant"] for r in rows)
    }


def table(summary, markdown=True):
    headers = [
        "策略",
        "次数",
        "通过/已判分",
        "通过率",
        "完整交付率",
        "误报",
        "总费用",
        "每交付",
        "P50/P95 秒",
    ]
    rows = []

    def fmt(value, spec, prefix=""):
        return prefix + format(value, spec) if value is not None else "—"

    for key, s in summary.items():
        rows.append(
            [
                key,
                str(s["runs"]),
                f"{s['passed']}/{s['verified']}" if s["verified"] else "—",
                fmt(s["pass_rate"], ".1%"),
                fmt(s["completion_rate"], ".1%") if s["verified"] else "—",
                str(s["false_complete"]) if s["verified"] else "—",
                fmt(s["total_cny"], ".4f", "¥"),
                fmt(s["cny_per_completed"], ".4f", "¥"),
                fmt(s["p50"], ".1f") + "/" + fmt(s["p95"], ".1f"),
            ]
        )
    if markdown:
        lines = [headers, ["---"] * len(headers), *rows]
        return "\n".join("| " + " | ".join(row) + " |" for row in lines)
    return "\n".join("  ".join(row) for row in [headers, *rows])
