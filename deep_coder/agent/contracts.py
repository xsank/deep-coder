"""Bind request obligations before execution. Planner fields are suggestions only."""

from __future__ import annotations

import re
from dataclasses import dataclass

from deep_coder.agent.acceptance import FILE_TOOLS, _file_scope, edit_requested
from deep_coder.agent.generation import file_generation
from deep_coder.agent.intent import asks_location, inspection, operations, wants_check
from deep_coder.agent.routing import Route
from deep_coder.agent.task import Plan, Task

READS = frozenset(
    {"read_file", "glob_files", "list_files", "grep_files", "git_status", "git_diff", "git_log"}
)
VERIFY = READS | {"exec_shell"}
_EXTERNAL = re.compile(
    r"联网|网页|上传|识别|扫描|文档解析|解析文档|\b(?:ocr|web|url|https?|upload)\b", re.I
)
_COMMAND = re.compile(r"执行命令|运行命令|\b(?:shell|git (?:push|commit|checkout|reset))\b", re.I)


@dataclass(frozen=True)
class Contract:
    goal: str
    check: bool = False

    @property
    def needs_change(self) -> bool:
        return self.goal in ("edit", "generate")

    @classmethod
    def resolve(cls, request: str, route: Route) -> Contract:
        if route.shortcut:
            return cls(
                {
                    "edit": "edit",
                    "rename": "edit",
                    "lookup": "lookup",
                    "read": "query",
                    "ocr": "external",
                    "search": "external",
                }[route.shortcut]
            )
        check = wants_check(request)
        if file_generation(request):
            return cls("generate", check)
        if edit_requested(request):
            return cls("edit", check)
        if check:
            return cls("verify", True)
        if _EXTERNAL.search(request) or _COMMAND.search(operations(request)):
            return cls("action")
        if asks_location(request):
            return cls("query")
        if inspection(request):
            return cls("analyze")
        return cls("open")

    def bind(self, plan: Plan, request: str = "") -> bool:
        """Intersect scopes. A read or verification cannot become an edit on follow-up."""
        for task in plan.tasks:
            self._bind_task(task)
        if self.goal == "edit":
            self._assign_targets(plan, request)
        return self.needs_change or any(t.requires_change for t in plan.tasks)

    @staticmethod
    def _assign_targets(plan: Plan, request: str) -> None:
        """Partition named files only when the approved tasks cover disjoint sets."""
        writers = [t for t in plan.tasks if t.requires_change and not t.output_path]
        if len(writers) < 2:
            return
        requested, _, protected = _file_scope(request)
        remaining = requested - protected
        groups = []
        for task in writers:
            if "move_file" in task.tools_needed:
                return
            names = _file_scope(task.description, infer_source=False)[0]
            if (
                not names
                or not names <= remaining
                or any(path.is_absolute() or ".." in path.parts for path in names)
            ):
                return
            groups.append(tuple(sorted(path.as_posix() for path in names)))
            remaining -= names
        if not remaining:
            for task, names in zip(writers, groups):
                task.assigned_paths = names

    def _bind_task(self, task: Task) -> None:
        tools = set(task.tools_needed)
        if task.allowed_tools is not None:
            # Local routes and generation already have tighter path and tool bounds.
            task.goal = (
                self.goal
                if not task.output_path
                else ("generate" if task.requires_change else "verify")
            )
            return
        if self.goal in ("query", "analyze", "verify"):
            task.goal = self.goal
            if self.goal == "verify" and tools and tools <= READS:
                task.goal = "query"
        elif task.purpose in ("query", "analyze") and not tools - READS:
            task.goal = "query"
        elif tools & FILE_TOOLS or (not tools and edit_requested(task.description)):
            task.goal = "edit"
        elif tools and tools <= READS:
            task.goal = "query"
        elif tools == {"exec_shell"} and (self.check or task.purpose == "verify"):
            task.goal = "verify"
        else:
            task.goal = "open"
        task.requires_change = task.goal == "edit"
        if task.goal in ("query", "analyze"):
            task.allowed_tools = READS
        if task.goal == "verify":
            task.allowed_tools = VERIFY

    def missing_check(self, plans: list[Plan]) -> bool:
        return self.check and not any(
            obs.tool == "exec_shell" and obs.exit_code == 0
            for plan in plans
            for task in plan.tasks
            for obs in task.observations
        )
