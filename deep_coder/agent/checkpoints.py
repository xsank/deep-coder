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

from deep_coder.agent.acceptance import FollowUp
from deep_coder.agent.routing import Route
from deep_coder.agent.task import Plan, TaskStatus
from deep_coder.models import ModelRole
from deep_coder.tools.base import FileSnapshot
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
            task.status = TaskStatus.PENDING
            task.result = task.error = None
            task.tool_errors.clear()
            task.resumed = True
            if not task.mutated:
                task.used_tools.clear()

    def describe(self) -> str:
        done = sum(t.status == TaskStatus.COMPLETED for t in self.plan.tasks)
        return (
            f"{self.id}  {self.status}  第 {len(self.previous) + 1} 轮 "
            f"{done}/{len(self.plan.tasks)}  {self.request.replace(chr(10), ' ')[:70]}"
        )


def _plan(raw: dict[str, Any]) -> Plan:
    plan = Plan.from_dict({"plan": raw["description"], "tasks": raw["tasks"]})
    plan.diagnostics = raw.get("diagnostics", {})
    plan.snapshot_end = raw.get("snapshot_end")
    plan.check_passed = raw.get("check_passed")
    if plan.snapshot_end is not None and (
        type(plan.snapshot_end) is not int or plan.snapshot_end < 0
    ):
        raise ValueError("无效快照位置")
    if plan.check_passed is not None and not isinstance(plan.check_passed, bool):
        raise ValueError("无效检查状态")
    for t, saved in zip(plan.tasks, raw["tasks"]):
        t.write_attempts = saved.get("write_attempts", 0)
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
            for role in ("planner", "executor", "reviewer"):
                route[role] = ModelRole(route[role])
            raw["route"] = Route(**route)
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
