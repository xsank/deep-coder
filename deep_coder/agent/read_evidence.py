"""Local evidence for separating speculative path lookups from required reads."""

from __future__ import annotations

from pathlib import Path

from deep_coder.agent.task import Task
from deep_coder.source_index import SOURCE_SUFFIXES
from deep_coder.tools.base import FileSnapshot
from deep_coder.tools.workspace import workspace_path


class ReadEvidence:
    """A single worker attempt. Only counts leave this object."""

    def __init__(self, root: Path, requirements: str):
        self.root = root
        self.requirements = requirements.casefold()
        self.probes: dict[str, tuple[Path, bool]] = {}
        self.reads: set[Path] = set()
        self.located: set[Path] = set()

    def observe(self, key: str, name: str | None, failure: str | None) -> None:
        self.probes.pop(key, None)
        if not name or failure not in (None, "not_found", "wrong_file_type"):
            return
        try:
            path = workspace_path(self.root, name).relative_to(self.root)
        except (OSError, TypeError, ValueError, RuntimeError):
            return
        if failure is None:
            self.reads.add(path)
            return
        # A named input, even a reference outside the edit list, is mandatory.
        if path.name and path.name.casefold() in self.requirements:
            return
        directory = failure == "wrong_file_type"
        if directory:
            if not (self.root / path).is_dir():
                return
        elif path.suffix not in SOURCE_SUFFIXES:
            return
        self.probes[key] = path, directory

    def edited(self, tool: str, snap: FileSnapshot) -> None:
        path = Path(snap.file_path).relative_to(self.root)
        # Exact replacement proves the old text was found. Overwriting a file
        # without reading it, or creating a new file, provides no such proof.
        if (
            snap.checked
            and snap.original_content is not None
            and snap.expected
            and snap.expected != snap.original_content
            and (tool in ("edit_file", "multi_edit_file") or path in self.reads)
        ):
            self.located.add(path)

    def reconcile(self, task: Task) -> None:
        if (
            not task.requires_change
            or (task.allowed_tools is not None and not task.edit_paths)
            or task.denied
            or task.remote_requested
            or not task.tool_errors
            or not task.tool_errors.keys() <= self.probes.keys()
        ):
            return
        changes = {Path(p) for p in task.changed_files}
        if not changes or not changes <= self.located:
            return
        for key in list(task.tool_errors):
            path, directory = self.probes[key]
            # Only a failed sibling source lookup or a directory containing
            # the actual target can be superseded by that target.
            if directory:
                resolved = any(path in dst.parents for dst in changes)
            else:
                resolved = path not in changes and any(path.suffix == dst.suffix for dst in changes)
            if resolved:
                task.tool_errors.pop(key)
                task.recovered_reads += 1
