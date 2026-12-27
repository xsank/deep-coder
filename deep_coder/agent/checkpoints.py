"""Private, workspace-bound recovery records. Never deserialize plans as runtime state."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from deep_coder.agent.acceptance import REVIEW_ISSUES, FollowUp, conditional_outputs
from deep_coder.agent.drafts import Draft
from deep_coder.agent.routing import Route
from deep_coder.agent.task import TASK_FAILURES, Observation, Plan, TaskStatus
from deep_coder.models import ModelRole
from deep_coder.tools.base import TOOL_ERROR_CODES, FileSnapshot
from deep_coder.tools.workspace import workspace_path

COMMANDS = {"/checkpoints", "/restore", "/rollback", "/context"}


@dataclass
class Run:
    request: str
    plan: Plan
    route: Route
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"
    required: bool = False
    summaries: list[str] = field(default_factory=list)
    followups: list[FollowUp] = field(default_factory=list)
    previous: list[Plan] = field(default_factory=list)
    conversation: list[dict[str, Any]] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    files: list[FileSnapshot] = field(default_factory=list)
    selection: list[str] = field(default_factory=list)
    check: str = ""
    checking: bool = False
    message: str = ""
    failure_code: str | None = None

    def prepare_resume(self) -> None:
        if self.status == "rolled_back":
            raise ValueError("此任务已回滚。")
        if self.checking:
            raise ValueError("上次检查命令执行结果不确定，请手动核对，不自动重放。")
        for task in self.plan.tasks:
            if task.status == TaskStatus.COMPLETED:
                continue
            if (
                task.pending_effect
                or task.remote_requested
                or task.denied
                or (
                    task.mutated
                    and (
                        not task.changed_files
                        or task.tool_errors
                        or any(
                            name.startswith("git_") or name == "exec_shell"
                            for name in task.used_tools
                        )
                    )
                )
            ):
                raise ValueError(
                    f"任务 {task.id} 涉及操作拒绝或未确认的副作用，不自动重放。"
                    "请核对文件，必要时使用 /rollback 后重新发起。"
                )
            # Early 0.2.5 builds pinned an empty draft to the fallback before
            # a conditional write was attempted. Re-evaluate only that empty state.
            if (
                task.failure_code == "path_mismatch"
                and not task.mutated
                and conditional_outputs(task.description)
                and task.draft
                and not task.draft.parts
                and task.draft.ready is None
                and not task.draft.segmented
                and not task.write_attempts
            ):
                task.draft = None
            task.status = TaskStatus.PENDING
            task.result = task.error = None
            task.failure_code = task.coverage = None
            # Pending read failures require a successful read of the same input.
            # A resume alone cannot supply that evidence.
            task.resumed = True
            if not task.mutated:
                task.used_tools.clear()
                task.observations.clear()

    def describe(self) -> str:
        done = sum(t.status == TaskStatus.COMPLETED for t in self.plan.tasks)
        return (
            f"{self.id}  {self.status}  第 {len(self.previous) + 1} 轮 "
            f"{done}/{len(self.plan.tasks)}  {self.request.replace(chr(10), ' ')[:70]}"
        )


_FILE_ISSUES = {
    "invalid_artifact",
    "no_write",
    "no_net_change",
    "wrong_target",
    "missing_target",
    "protected_target",
    "snapshot_conflict",
    "stale_dependency",
    "inconsistent_files",
}
_ROUND_FAILURES = (
    TASK_FAILURES | _FILE_ISSUES | {"task_failed", "check_failed", "file_check", "invalid_review"}
)


def _error_counts(counts: dict[str, int]) -> dict[str, int]:
    if not isinstance(counts, dict) or any(
        k not in TOOL_ERROR_CODES or type(v) is not int or v < 0 for k, v in counts.items()
    ):
        raise ValueError("无效工具错误计数")
    return counts


def _plan(raw: dict[str, Any]) -> Plan:
    plan = Plan.from_dict({"plan": raw["description"], "tasks": raw["tasks"]})
    plan.merged_tasks = raw.get("merged_tasks", 0)
    if type(plan.merged_tasks) is not int or not 0 <= plan.merged_tasks < 64:
        raise ValueError("无效合并计数")
    # These fields are exported by exec on restore. Do not copy arbitrary
    # strings, extra keys or private tool errors into public diagnostics.
    diag = raw.get("diagnostics", {})
    counters = {
        "write_attempts",
        "unresolved_tool_errors",
        "net_files",
        "recovered_reads",
        "truncations",
    }
    if (
        not isinstance(diag, dict)
        or diag.keys()
        - counters
        - {"file_issue", "failure_code", "tool_errors", "edit_gap", "review_issue", "repair_issue"}
        or any(diag[k] not in REVIEW_ISSUES for k in ("review_issue", "repair_issue") if k in diag)
        or any(type(diag[k]) is not int or diag[k] < 0 for k in counters & diag.keys())
        or diag.get("file_issue") not in _FILE_ISSUES | {None}
        or diag.get("failure_code") not in _ROUND_FAILURES | {None}
        or diag.get("edit_gap", "")
        not in ("", "没有成功的文件写入", "没有文件净变化", "修改未命中目标文件")
    ):
        raise ValueError("无效的轮次诊断")
    _error_counts(diag.get("tool_errors", {}))
    plan.diagnostics = diag
    plan.snapshot_end = raw.get("snapshot_end")
    plan.check_passed = raw.get("check_passed")
    if plan.snapshot_end is not None and (
        type(plan.snapshot_end) is not int or plan.snapshot_end < 0
    ):
        raise ValueError("无效快照位置")
    if plan.check_passed is not None and not isinstance(plan.check_passed, bool):
        raise ValueError("无效检查状态")
    for t, saved in zip(plan.tasks, raw["tasks"]):
        observations = saved.get("observations", [])
        if not isinstance(observations, list) or len(observations) > 12:
            raise ValueError("无效工具证据")
        for record in observations:
            obs = Observation(**record)
            if (
                any(
                    not isinstance(x, str) or len(x) > 800
                    for x in (obs.tool, obs.subject, obs.excerpt)
                )
                or obs.exit_code is not None
                and type(obs.exit_code) is not int
            ):
                raise ValueError("无效工具证据")
            t.observations.append(obs)
        t.goal = saved.get("goal", "")
        if not isinstance(t.goal, str) or len(t.goal) > 32:
            raise ValueError("无效任务目标")
        t.truncations = saved.get("truncations", 0)
        if type(t.truncations) is not int or t.truncations < 0:
            raise ValueError("无效的输出截断次数")
        if saved.get("draft") is not None:
            t.draft = Draft.load(saved["draft"])
        t.choice_preview = saved.get("choice_preview", "")
        if not isinstance(t.choice_preview, str) or len(t.choice_preview) > 480:
            raise ValueError("无效的条件写入预览")
        t.tool_error_counts = _error_counts(saved.get("tool_error_counts", {}))
        t.recovered_reads = saved.get("recovered_reads", 0)
        if type(t.recovered_reads) is not int or t.recovered_reads < 0:
            raise ValueError("无效的探查计数")
        t.failure_code = saved.get("failure_code")
        t.coverage = saved.get("coverage")
        if (
            t.failure_code is not None
            and t.failure_code not in TASK_FAILURES
            or t.coverage not in (None, "dependency", "duplicate")
        ):
            raise ValueError("无效的任务诊断")
        t.write_attempts = saved.get("write_attempts", 0)
        if type(t.write_attempts) is not int or t.write_attempts < 0:
            raise ValueError("无效的写入计数")
        for key in (
            "retry_count",
            "evidence",
            "tool_errors",
            "denied",
            "mutated",
            "remote_requested",
            "pending_effect",
            "resumed",
            "requires_change",
        ):
            setattr(t, key, saved[key])
        t.status = TaskStatus(saved["status"])
        # Older checkpoints may contain both the result and a stale error.
        t.result = saved["result"] if t.status == TaskStatus.COMPLETED else None
        t.error = saved["error"] if t.status == TaskStatus.FAILED else None
        t.changed_files = set(saved["changed_files"])
        t.used_tools = set(saved["used_tools"])
    return plan


class Checkpoints:
    def __init__(self, root: Path, directory: Path | None = None):
        self.root = root.resolve()
        key = hashlib.sha256(os.fsencode(self.root)).hexdigest()
        self.directory = (directory or Path.home() / ".deep-coder" / "checkpoints") / key

    def _path(self, id: str) -> Path:
        if not re.fullmatch("[0-9a-f]{12}", id):
            raise ValueError("无效检查点 ID")
        path = self.directory / f"{id}.json"
        if path.is_symlink():
            raise ValueError("无效检查点路径")
        return path

    def save(self, run: Run) -> None:
        path = self._path(run.id)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = dict(
            version=1,
            workspace=str(self.root),
            time=datetime.now(timezone.utc).isoformat(),
            run=asdict(run),
        )
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.directory, delete=False
        ) as stream:
            tmp = Path(stream.name)
            try:
                json.dump(data, stream, ensure_ascii=False, default=sorted)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)

    def recent(self) -> list[str]:
        paths = (p for p in self.directory.glob("*.json") if not p.is_symlink())
        return [p.stem for p in sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)]

    def listing(self) -> str:
        rows = []
        for id in self.recent()[:20]:
            try:
                rows.append(self.load(id).describe())
            except (OSError, ValueError):
                rows.append(f"{id}  损坏或不可读取")
        return "\n".join(rows) or "当前工作区没有检查点。"

    def load(self, id: str) -> Run:
        if not id:
            recent = self.recent()
            if not recent:
                raise ValueError("当前工作区没有检查点。")
            id = recent[0]
        path = self._path(id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["version"] != 1 or data["workspace"] != str(self.root):
                raise ValueError("检查点版本或工作区不匹配")
            raw = data["run"]
            if raw["id"] != id:
                raise ValueError("检查点 ID 不匹配")
            plan = raw["plan"] = _plan(raw["plan"])
            raw["previous"] = [_plan(p) for p in raw["previous"]]
            raw["followups"] = [FollowUp(**item) for item in raw.get("followups", [])]
            route = raw["route"]
            paths = route.get("edit_paths", [])
            if route["shortcut"] == "rename":
                if not (
                    isinstance(paths, list)
                    and 2 <= len(paths) <= 4
                    and all(
                        isinstance(p, str)
                        and p
                        and self.root / p == workspace_path(self.root, p)
                        and not Path(p).is_absolute()
                        for p in paths
                    )
                    and len(set(paths)) == len(paths)
                    and not route["target"]
                ):
                    raise ValueError("无效的改名范围")
            elif paths:
                raise ValueError("无效的改名范围")
            route["edit_paths"] = tuple(paths)
            for role in ("planner", "executor", "reviewer"):
                route[role] = ModelRole(route[role])
            raw["route"] = Route(**route)
            if paths:
                first = (raw["previous"] or [plan])[0]
                original = raw["route"].local_plan(raw["request"])
                if (
                    len(first.tasks) != 1
                    or first.tasks[0].description != original.tasks[0].description
                ):
                    raise ValueError("改名范围与原始计划不一致")
            if raw["route"].shortcut:
                if len(plan.tasks) != 1:
                    raise ValueError("无效任务范围")
                raw["route"].apply_scope(plan.tasks[0])
            raw["files"] = [FileSnapshot(**f) for f in raw["files"]]
            for f in raw["files"]:
                if not f.checked or workspace_path(self.root, f.file_path) != Path(f.file_path):
                    raise ValueError("无效文件快照")
            return Run(**raw)
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            raise ValueError("检查点损坏") from exc
