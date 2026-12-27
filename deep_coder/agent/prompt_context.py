"""Bounded request views. Keep full messages, evidence and snapshots in local state."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from deep_coder.client import UsageStats, estimate
from deep_coder.config import Config
from deep_coder.models import ModelRole


def context_allowance(
    config: Config, usage: UsageStats | None, role: ModelRole, messages: list[dict[str, Any]]
) -> int:
    """Soft character allowance for optional context, never a replacement for billing."""
    headroom = config.model.context_limit - estimate(messages)
    # Use at most a quarter of the remaining context for automatic excerpts.
    # One char per token is conservative for mixed CJK/code.
    cap = max(0, min(8000, headroom // 4))
    if isinstance(usage, UsageStats) and usage.budget_cny:
        model = config.model.pro_model if role == ModelRole.PRO else config.model.flash_model
        rate = usage.estimated_cost(model, 1000, 0)
        if not rate:
            return 0
        cap = min(cap, int(usage.remaining * 250 / rate))
    return cap


def clipped(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = "\n… 中间已截断 …\n"
    available = limit - len(marker)
    tail = available // 3
    return text[: available - tail] + marker + text[-tail:]


def compact_edit_call(call: dict, args: dict) -> dict:
    """After a successful edit, omit only old text also present in the replacement."""
    old, new = args.get("old_string"), args.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str) or len(old) < 640 or old == new:
        return call
    # Linear time even for minified files. Keep the full replacement and a little
    # context on both sides of the original edit, including pure insertions.
    left = len(os.path.commonprefix((old, new)))
    right = len(os.path.commonprefix((old[left:][::-1], new[left:][::-1])))
    start = left - 80 if left > 240 else 0
    end = len(old) - right + 80 if right > 240 else len(old)
    if start == 0 and end == len(old):
        return call
    before = f"… [同新文本，省略前 {start} 字符] …" if start else ""
    after = f"… [同新文本，省略后 {len(old) - end} 字符] …" if end < len(old) else ""
    view = dict(args, old_string=before + old[start:end] + after)
    arguments = json.dumps(view, ensure_ascii=False, separators=(",", ":"))
    return dict(call, function=dict(call["function"], arguments=arguments))


def dependency_summary(results: list[tuple[str, str]]) -> str:
    """Keep one bounded copy per distinct result. Never trim the task's own constraints."""
    if not results:
        return ""
    groups: dict[str, list[str]] = {}
    for name, text in results:
        if text:
            groups.setdefault(text, []).append(name)
    limit = min(1800, 4800 // max(1, len(groups)))
    return "".join(
        f"\nCompleted dependency [{clipped(', '.join(ids), 80)}]: {clipped(text, limit)}"
        for text, ids in groups.items()
    )


def planning_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retain user constraints and the latest turn. Shorten older plain reports only."""
    view = []
    for i, message in enumerate(messages):
        if (
            i < len(messages) - 2
            and message.get("role") == "assistant"
            and not message.get("tool_calls")
            and isinstance(message.get("content"), str)
        ):
            message = dict(message, content=clipped(message["content"], 1200))
            message.pop("reasoning_content", None)
        view.append(message)
    return view


def edit_read(text: str, query: str, limit: int = 8000) -> str:
    """Select windows from a default numbered read. Explicit range reads stay verbatim."""
    if len(text) <= limit:
        return text
    words = set(re.findall(r"[a-z_][a-z0-9_]{2,}", query.lower(), re.ASCII))
    words -= {"def", "class", "the", "and", "return", "file", "fix", "from", "for", "this"}
    lines = text.split("\n")

    def score(line: str) -> int:
        identifiers = re.findall(r"[a-z_][a-z0-9_]{2,}", line[:500].lower(), re.ASCII)
        hits = words.intersection(identifiers)
        declaration = bool({"class", "def", "function", "func", "interface"} & set(identifiers))
        return len(hits) * (2 if declaration else 1)

    ranked = sorted(range(len(lines)), key=lambda i: -score(lines[i]))
    selected: set[int] = set()
    note = (
        "\n… 默认读取已压缩，保留原行号。需要更多原文时用 read_file(offset=起始行-1, limit=行数)。"
    )
    remaining = limit - len(note)
    # Account for one possible gap marker per line. Never splice partial lines.
    for i in [ranked[0], 0, len(lines) - 1, *ranked[1:]]:
        if i in selected or remaining <= 0:
            continue
        window = range(max(0, i - 4), min(len(lines), i + 10))
        for j in (i, *window):
            if j not in selected and len(lines[j]) + 3 <= remaining:
                selected.add(j)
                remaining -= len(lines[j]) + 3
    result = []
    last = -1
    for i in sorted(selected):
        if last + 1 < i:
            result.append("…")
        result.append(lines[i])
        last = i
    return "\n".join(result) + note
