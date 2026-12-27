"""Tool base class, registry, snapshot tracker, and OpenAI function schema generation."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Optional

from deep_coder.client import DeepSeekClient, UsageStats
from deep_coder.config import Config
from deep_coder.tools.workspace import file_version, workspace_path

TOOL_ERROR_CODES = frozenset(
    {
        "unknown_tool",
        "invalid_arguments",
        "path_rejected",
        "snapshot_conflict",
        "not_found",
        "wrong_file_type",
        "edit_mismatch",
        "edit_ambiguous",
        "command_failed",
        "execution_error",
    }
)


@dataclass
class ToolResult:
    content: str
    success: bool = True
    metadata: Optional[dict[str, Any]] = None
    error_code: str = ""

    @classmethod
    def ok(cls, content: str, **metadata: Any) -> ToolResult:
        return cls(content=content, success=True, metadata=metadata or None)

    @classmethod
    def error(cls, message: str, code: str = "execution_error") -> ToolResult:
        return cls(content=message, success=False, error_code=code)


class Tool(ABC):
    """Base class for all tools."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def parameters(self) -> dict[str, Any]: ...

    @property
    def is_read_only(self) -> bool:
        return False

    @property
    def requires_approval(self) -> bool:
        return not self.is_read_only

    @abstractmethod
    async def execute(self, **kwargs: Any) -> ToolResult: ...

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class DeepSeekTool(Tool):
    """External requests are read-only locally, but require a separate grant."""

    is_read_only = True
    requires_approval = True
    permission = "web_allowed"


@dataclass
class FileSnapshot:
    """Records a file's state before modification for undo support."""

    file_path: str
    original_content: Optional[str]
    existed: bool
    expected: Optional[str] = None
    checked: bool = False
    group: int = 1
    mode: int | None = None
    expected_mode: int | None = None
    run_id: str = ""
    writer_id: str = ""

    @classmethod
    def read(cls, path: Path) -> FileSnapshot:
        if not path.exists():
            return cls(str(path), None, False)
        if not path.is_file():
            raise ValueError("文件工具仅支持普通文件")
        return cls(str(path), path.read_bytes().decode("utf-8"), True, mode=path.stat().st_mode)


class SnapshotTracker:
    """Session baselines for diff and a separate per-operation undo stack."""

    def __init__(self) -> None:
        self._snapshots: list[FileSnapshot] = []
        self._modified_files: dict[str, str | None] = {}

    def capture(self, file_path: str) -> None:
        snap = FileSnapshot.read(Path(file_path).expanduser().resolve())
        if self._snapshots and self._snapshots[-1] == snap:
            return
        self._snapshots.append(snap)
        self._modified_files.setdefault(snap.file_path, snap.original_content)

    def record(self, before: list[FileSnapshot]) -> None:
        for snap in before:
            after = FileSnapshot.read(Path(snap.file_path))
            snap.expected, snap.expected_mode = after.original_content, after.mode
            snap.checked = True
            snap.group = len(before)
            self._modified_files.setdefault(snap.file_path, snap.original_content)
        self._snapshots.extend(before)

    def mark(self) -> int:
        return len(self._snapshots)

    def since(self, mark: int) -> list[FileSnapshot]:
        return self._snapshots[mark:]

    def attach(self, records: list[FileSnapshot]) -> int:
        """Import a checkpoint without adding its changes to another request."""
        self.clear()
        self._snapshots.extend(records)
        for snap in records:
            self._modified_files.setdefault(snap.file_path, snap.original_content)
        return 0

    def forget(self, run_id: str) -> None:
        self.attach([s for s in self._snapshots if s.run_id != run_id])

    @staticmethod
    def preflight(records: list[FileSnapshot], root: Path | None = None) -> list[FileSnapshot]:
        """Coalesce repeated writes only if every intermediate state matches."""
        changes: dict[str, FileSnapshot] = {}
        for snap in records:
            previous = changes.get(snap.file_path)
            if previous:
                if (previous.expected, previous.expected_mode) != (
                    snap.original_content,
                    snap.mode,
                ):
                    raise ValueError(f"任务执行期间文件被外部修改，已停止操作。{snap.file_path}")
                previous.expected = snap.expected
                previous.expected_mode = snap.expected_mode
            else:
                changes[snap.file_path] = replace(snap)
        for snap in changes.values():
            path = Path(snap.file_path)
            if root and workspace_path(root, snap.file_path) != path:
                raise ValueError("检查点路径无效")
            if (
                path.resolve() != path
                or path.is_symlink()
                or (path.exists() and path.stat().st_nlink > 1)
            ):
                raise ValueError(f"文件在操作后已修改，已停止撤销。{path}")
            current = FileSnapshot.read(path)
            if snap.checked and (current.original_content, current.mode) != (
                snap.expected,
                snap.expected_mode,
            ):
                raise ValueError(f"文件在操作后已修改，已停止操作，避免覆盖外部改动。{path}")
        return list(changes.values())

    @staticmethod
    def _restore(path: Path, content: str | None, mode: int | None) -> None:
        if content is None:
            path.unlink(missing_ok=True)
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(content.encode("utf-8"))
                stream.close()
                if mode is not None:
                    tmp.chmod(mode & 0o7777)
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)

    @classmethod
    def rollback(cls, records: list[FileSnapshot], root: Path | None = None) -> None:
        changes = cls.preflight(records, root)
        applied: list[FileSnapshot] = []
        try:
            for snap in reversed(changes):
                if snap.checked and (snap.original_content, snap.mode) == (
                    snap.expected,
                    snap.expected_mode,
                ):
                    continue
                cls.preflight([snap], root)
                cls._restore(Path(snap.file_path), snap.original_content, snap.mode)
                applied.append(snap)
        except Exception as exc:
            errors = []
            for snap in reversed(applied):
                try:
                    cls._restore(Path(snap.file_path), snap.expected, snap.expected_mode)
                except OSError:
                    errors.append(snap.file_path)
            if errors:
                raise OSError(f"回滚及补偿失败，请手动检查 {errors}") from exc
            raise

    def undo_last(self) -> Optional[str]:
        if not self._snapshots:
            return None
        group = self._snapshots[-self._snapshots[-1].group :]
        self.rollback(group)
        del self._snapshots[-len(group) :]
        for snap in group:
            if not any(prev.file_path == snap.file_path for prev in self._snapshots):
                self._modified_files.pop(snap.file_path, None)
        return group[0].file_path

    def get_diffs(self) -> list[tuple[str, str | None, str | None]]:
        """Returns list of (path, original, current) for modified files."""
        results = []
        for fpath, original in self._modified_files.items():
            path = Path(fpath)
            current = (
                path.read_bytes().decode("utf-8", errors="replace")
                if path.is_file() and path.resolve() == path
                else None
            )
            if original != current:
                results.append((fpath, original, current))
        return results

    def clear(self) -> None:
        self._snapshots.clear()
        self._modified_files.clear()

    @property
    def has_changes(self) -> bool:
        return bool(self.get_diffs())


class ToolRegistry:
    """Bind native tools to one workspace and enforce hard limits at dispatch."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.hidden_tools: set[str] = set()
        self.snapshots = SnapshotTracker()
        self.root = Path.cwd().resolve()
        self.config = Config()
        self.usage: UsageStats | None = None
        self.client: DeepSeekClient | None = None
        self._mutation_lock = asyncio.Lock()
        # A document can be 100 MiB before parsing or encoding.
        self._upload_slots = asyncio.Semaphore(2)

    def enabled(self, name: str) -> bool:
        if name == "exec_shell":
            return self.config.shell_allowed
        tool = self.get(name)
        if isinstance(tool, DeepSeekTool):
            return getattr(self.config, tool.permission)
        return True

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def list_tools(self) -> list[Tool]:
        return list(self._tools.values())

    def visible_tools(self) -> list[Tool]:
        return [
            tool
            for tool in self._tools.values()
            if self.enabled(tool.name) and tool.name not in self.hidden_tools
        ]

    def to_openai_tools(self) -> list[dict[str, Any]]:
        return [tool.to_openai_schema() for tool in self.visible_tools()]

    async def dispatch(
        self, name: str, arguments: str, *, expected: tuple[Path, str] | None = None
    ) -> ToolResult:
        tool = self._tools.get(name)
        if not tool:
            return ToolResult.error(f"Tool not found: {name}", "unknown_tool")
        if not self.enabled(name):
            return ToolResult.error(f"配置已禁用 {name}")
        try:
            kwargs = json.loads(arguments) if arguments else {}
            if not isinstance(kwargs, dict):
                return ToolResult.error("Invalid arguments: expected object", "invalid_arguments")
            if isinstance(tool, DeepSeekTool) and tool.permission == "documents_allowed":
                async with self._upload_slots:
                    return await self._execute(tool, kwargs)
            if tool.is_read_only:
                return await self._execute(tool, kwargs)
            async with self._mutation_lock:
                if expected is not None:
                    path, version = expected
                    if (
                        name not in {"write_file", "edit_file", "multi_edit_file", "insert_text"}
                        or workspace_path(self.root, kwargs["file_path"]) != path
                        or file_version(path) != version
                    ):
                        return ToolResult.error("生成期间目标文件已改变。", "snapshot_conflict")
                return await self._execute(tool, kwargs)
        except json.JSONDecodeError as e:
            return ToolResult.error(f"Invalid JSON arguments: {e}", "invalid_arguments")
        except TypeError as e:
            return ToolResult.error(
                f"Invalid arguments for tool '{name}': {e}", "invalid_arguments"
            )
        except Exception as e:
            return ToolResult.error(f"Tool execution failed: {e}")

    async def _execute(self, tool: Tool, args: dict[str, Any]) -> ToolResult:
        name = tool.name
        if name in ("list_files", "grep_files", "glob_files"):
            args.setdefault("path", ".")
            pattern = args.get("glob" if name == "grep_files" else "pattern") or "*"
            if ".." in Path(pattern).parts or Path(pattern).anchor:
                raise ValueError("Invalid workspace glob")
        if name == "exec_shell":
            args.setdefault("cwd", ".")
            if self.config.shell_rules.decide(args.get("command"), args["cwd"]) == "deny":
                return ToolResult.error("命令被本机规则拒绝或参数无效")
        for key in ("path", "file_path", "source", "destination", "cwd"):
            if key in args:
                try:
                    args[key] = str(workspace_path(self.root, args[key]))
                except ValueError as exc:
                    return ToolResult.error(f"Tool execution failed: {exc}", "path_rejected")
        if name.startswith("git_"):
            if self.root != Path.cwd().resolve():
                raise ValueError("Git 工作目录不匹配")
            for arg in ("ref", "branch", "create", "delete"):
                if args.get(arg) and args[arg].startswith("-"):
                    raise ValueError("Invalid git argument")
            if name == "git_commit" and args.get("files"):
                for path in args["files"]:
                    file = workspace_path(self.root, path)
                    if file.is_dir() or path.startswith(("-", ":")):
                        raise ValueError("Invalid git file")
        before = []
        if name in ("write_file", "edit_file", "multi_edit_file", "delete_file", "insert_text"):
            before = [FileSnapshot.read(Path(args["file_path"]))]
        elif name == "move_file":
            if Path(args["destination"]).exists():
                raise ValueError("移动目标已存在，请指定新文件名")
            before = [FileSnapshot.read(Path(args[k])) for k in ("source", "destination")]
        if isinstance(tool, DeepSeekTool):
            if self.usage is not None:
                self.usage.check_budget()
            if name == "parse_document":
                return await tool.execute(
                    **args, model=self.config.model, usage=self.usage, client=self.client
                )
            return await tool.execute(**args, model=self.config.model, usage=self.usage)
        result = await tool.execute(**args)
        if before and result.success:
            self.snapshots.record(before)
            snap = before[0]
            result.metadata = dict(
                result.metadata or {},
                changes=before,
                file_path=snap.file_path,
                old_content=snap.original_content,
                new_content=snap.expected,
            )
        return result


def create_default_registry() -> ToolRegistry:
    from deep_coder.tools.documents import OCRTool, ParseDocumentTool
    from deep_coder.tools.file_ops import (
        DeleteFileTool,
        EditFileTool,
        InsertTextTool,
        ListFilesTool,
        MoveFileTool,
        MultiEditFileTool,
        ReadFileTool,
        WriteFileTool,
    )
    from deep_coder.tools.git import (
        GitBranchTool,
        GitCheckoutTool,
        GitCommitTool,
        GitDiffTool,
        GitLogTool,
        GitStatusTool,
    )
    from deep_coder.tools.search import GlobFilesTool, GrepFilesTool
    from deep_coder.tools.shell import ExecShellTool
    from deep_coder.tools.web import WebFetchTool, WebSearchTool

    registry = ToolRegistry()
    registry.register(ReadFileTool())
    registry.register(WriteFileTool())
    registry.register(EditFileTool())
    registry.register(MultiEditFileTool())
    registry.register(InsertTextTool())
    registry.register(DeleteFileTool())
    registry.register(MoveFileTool())
    registry.register(ListFilesTool())
    registry.register(GrepFilesTool())
    registry.register(GlobFilesTool())
    registry.register(ExecShellTool())
    registry.register(GitStatusTool())
    registry.register(GitDiffTool())
    registry.register(GitLogTool())
    registry.register(GitCommitTool())
    registry.register(GitBranchTool())
    registry.register(GitCheckoutTool())
    registry.register(WebSearchTool())
    registry.register(WebFetchTool())
    registry.register(OCRTool())
    registry.register(ParseDocumentTool())
    return registry
