"""Bounded request views. Keep full messages, evidence and snapshots in local state."""

from __future__ import annotations

import re
from typing import Any


def clipped(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = "\n… 中间已截断 …\n"
    available = limit - len(marker)
    tail = available // 3
    return text[: available - tail] + marker + text[-tail:]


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
