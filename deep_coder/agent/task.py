"""Task data model for the agent system."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from graphlib import TopologicalSorter
from typing import Any, Optional

from deep_coder.agent.drafts import GENERATION_FAILURES, Draft

TASK_FAILURES = frozenset(
    {
        *GENERATION_FAILURES,
        "worker_error",
        "denied",
        "tool_error",
        "repeated_tool_error",
        "empty_response",
        "no_tool_result",
        "no_task_change",
        "iteration_limit",
        "timeout",
        "blocked",
        "budget",
    }
)


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    RETRYING = "retrying"


@dataclass
class Observation:
    """Bounded native tool evidence, kept separately from model answers."""

    tool: str
    subject: str
    excerpt: str
    exit_code: int | None = None


@dataclass
class Task:
    id: str
    description: str
    tools_needed: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    context: str = ""
    status: TaskStatus = TaskStatus.PENDING
    result: Optional[str] = None
    error: Optional[str] = None
    retry_count: int = 0
    write_attempts: int = field(default=0, init=False)
    evidence: list[str] = field(default_factory=list)
    tool_errors: dict[str, str] = field(default_factory=dict)
    tool_error_counts: dict[str, int] = field(default_factory=dict, init=False)
    recovered_reads: int = field(default=0, init=False)
    denied: bool = False
    mutated: bool = False
    remote_requested: bool = False
    pending_effect: str = ""
    resumed: bool = False
    failure_code: str | None = field(default=None, init=False)
    coverage: str | None = field(default=None, init=False)
    # Runtime only. No scope or evidence is accepted from a model-generated plan.
    allowed_tools: frozenset[str] | None = None
    file_target: str = ""
    edit_paths: tuple[str, ...] = field(default=(), init=False)
    output_path: str = field(default="", init=False)
    output_choices: tuple[str, ...] = field(default=(), init=False)
    choice_preview: str = field(default="", init=False, repr=False)
    draft: Draft | None = field(default=None, init=False, repr=False)
    truncations: int = field(default=0, init=False)
    requires_change: bool = False
    used_tools: set[str] = field(default_factory=set)
    changed_files: set[str] = field(default_factory=set)
    purpose: str = ""
    goal: str = field(default="", init=False)
    assigned_paths: tuple[str, ...] = field(default=(), init=False)
    observations: list[Observation] = field(default_factory=list, init=False)

    @property
    def stopped_generation(self) -> bool:
        return self.failure_code in GENERATION_FAILURES or bool(self.draft and self.draft.segmented)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Task:
        if not isinstance(data, dict) or not all(
            isinstance(data.get(k), str) and data[k].strip() for k in ("id", "description")
        ):
            raise ValueError("Task requires a nonempty id and description")
        for key in ("tools_needed", "depends_on"):
            items = data.get(key, [])
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise ValueError(f"Invalid {key}")
        if not isinstance(data.get("context", ""), str):
            raise ValueError("Invalid task context")
        purpose = data.get("purpose", "")
        return cls(
            id=data["id"],
            description=data["description"],
            tools_needed=data.get("tools_needed", []),
            depends_on=data.get("depends_on", []),
            context=data.get("context", ""),
            purpose=purpose if purpose in ("query", "analyze", "verify", "edit", "action") else "",
        )

    @property
    def is_ready(self) -> bool:
        return self.status == TaskStatus.PENDING and not self.depends_on

    def mark_running(self) -> None:
        self.status = TaskStatus.RUNNING

    def mark_completed(self, result: str) -> None:
        self.status = TaskStatus.COMPLETED
        self.result = result
        self.error = None
        self.failure_code = None

    def mark_failed(self, error: str, code: str = "worker_error") -> None:
        self.coverage = None
        self.failure_code = "denied" if self.denied else code
        self.status = TaskStatus.FAILED
        self.error = error
        self.result = None

    def mark_retrying(self) -> None:
        self.failure_code = self.coverage = None
        self.status = TaskStatus.RETRYING
        self.retry_count += 1
        self.result = None
        self.error = None


RoundDiagnostics = dict[str, int | str | dict[str, int] | None]


@dataclass
class Plan:
    description: str
    tasks: list[Task]
    # Runtime evidence, never accepted from a model-generated plan.
    diagnostics: RoundDiagnostics = field(default_factory=dict, init=False)

    merged_tasks: int = field(default=0, init=False)
    # Boundary in the request's undo stack, preserved when a review is resumed.
    snapshot_end: int | None = field(default=None, init=False)
    check_passed: bool | None = field(default=None, init=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Plan:
        return cls(
            description=data.get("plan", ""),
            tasks=[Task.from_dict(t) for t in data.get("tasks", [])],
        )

    def __post_init__(self) -> None:
        if not isinstance(self.description, str) or len(self.tasks) > 64:
            raise ValueError("Invalid plan description or too many tasks")
        graph = {task.id: task.depends_on for task in self.tasks}
        if len(graph) != len(self.tasks):
            raise ValueError("Duplicate task id")
        if any(dep not in graph for deps in graph.values() for dep in deps):
            raise ValueError("Missing dependency")
        TopologicalSorter(graph).prepare()  # Raises CycleError (ValueError) before any work.

    def get_ready_tasks(self) -> list[Task]:
        completed_ids = {t.id for t in self.tasks if t.status == TaskStatus.COMPLETED}
        ready = []
        for task in self.tasks:
            if task.status != TaskStatus.PENDING:
                continue
            if all(dep in completed_ids for dep in task.depends_on):
                ready.append(task)
        return ready

    @property
    def is_complete(self) -> bool:
        return all(t.status in (TaskStatus.COMPLETED, TaskStatus.FAILED) for t in self.tasks)

    @property
    def failed_tasks(self) -> list[Task]:
        return [t for t in self.tasks if t.status == TaskStatus.FAILED]
