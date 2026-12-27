"""Build a bounded review view from preflighted files, never from model claims."""

from __future__ import annotations

import difflib
import re
from bisect import bisect_right
from itertools import chain
from pathlib import Path

from deep_coder.agent.prompt_context import clipped
from deep_coder.agent.routing import _FILES
from deep_coder.tools.base import FileSnapshot

_BRANCH = re.compile(
    r"^[+-]\s*(?:if|elif|else|case|switch|except|catch|raise|throw|assert|return|"
    r"for|while|def|class|func|function)\b"
)
_NOTICE = "… 差异已压缩，省略处以 … 标记。缺少关键证据时请指定文件和行范围补读。\n"


def _patch(snap: FileSnapshot) -> str:
    old, new = snap.original_content, snap.expected
    diff = difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), lineterm="")
    # The caller supplies a single workspace-relative file header.
    next(diff, None)
    next(diff, None)
    return "\n".join(diff) or "文件存在状态或换行符改变"


def compact_patch(patch: str, limit: int) -> str:
    """Keep small patches verbatim. Share space across hunks before filling context."""
    if len(patch) <= limit:
        return patch
    if limit < 160:
        return "… 差异已压缩"[: max(0, limit)]
    lines = patch.split("\n")
    headers = [i for i, line in enumerate(lines) if line.startswith("@@ ")]
    edges = []
    for start, end in zip(headers, headers[1:] + [len(lines)]):
        edits = [i for i in range(start + 1, end) if lines[i].startswith(("+", "-"))]
        if edits:
            edges.extend((edits[0], edits[-1]))
    critical = [i for i, line in enumerate(lines) if _BRANCH.match(line)]
    changed = [i for i, line in enumerate(lines) if line.startswith(("+", "-"))]
    remaining = limit - len(_NOTICE) - 2  # Allow a final gap marker.
    chosen: dict[int, str] = {}
    # Keep each retained edit with its line numbers. Headers alone would exhaust
    # the whole budget for a generated change touching hundreds of small hunks.
    anchors = []
    for group in (critical, edges):
        if group:
            anchors.extend((group[0], group[-1], group[len(group) // 2]))
    for i in chain(anchors, critical, edges, changed, range(len(lines))):
        if remaining < 4:
            break
        if i in chosen or lines[i].startswith("@@ "):
            continue
        hunk = bisect_right(headers, i) - 1
        indices = [i]
        if hunk >= 0 and headers[hunk] not in chosen:
            indices.append(headers[hunk])
        batch = {j: clipped(lines[j], min(360, limit // 5)) for j in indices}
        # Reserve a newline and possible gap marker for every selected line.
        cost = sum(len(line) + 3 for line in batch.values())
        if cost <= remaining:
            chosen.update(batch)
            remaining -= cost
    result = []
    last = -1
    for i in sorted(chosen):
        if i > last + 1:
            result.append("…")
        result.append(chosen[i])
        last = i
    if last < len(lines) - 1:
        result.append("…")
    return _NOTICE + "\n".join(result)


def review_changes(root: Path, files: tuple[FileSnapshot, ...], request: str = "") -> str:
    """Allocate unused space from small files to larger edits, once per request."""
    if not files:
        return ""
    limit = min(10000, 6000 + 1400 * (len(files) - 1))
    parts = []
    # Reserve enough room to identify skipped files as a group in large changesets.
    targets = {str(root / path) for path in _FILES.findall(request)}
    visible = sorted(files, key=lambda f: (f.file_path not in targets, f.file_path))[:32]
    if len(visible) < len(files):
        parts.append(f"… 另有 {len(files) - len(visible)} 个文件未展示差异。")
    pending = []
    for snap in visible:
        name = Path(snap.file_path).relative_to(root).as_posix()
        state = "修改"
        if snap.original_content is None:
            state = "新增"
        elif snap.expected is None:
            state = "删除"
        header = f"[{state}] {clipped(name, 120)}\n"
        pending.append((header, _patch(snap)))
    space = limit - sum(len(p) + 1 for p in parts) - sum(len(h) + 1 for h, _ in pending)
    pending.sort(key=lambda item: len(item[1]), reverse=True)
    while pending:
        share = space // len(pending)
        header, patch = pending.pop()
        text = compact_patch(patch, share)
        parts.append(header + text)
        space -= len(text)
    return "\n".join(parts)
