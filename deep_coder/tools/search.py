"""Search tools: grep and glob."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from deep_coder.tools.base import Tool, ToolResult
from deep_coder.tools.workspace import visible, workspace_path

BINARY_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".ico",
    ".svg",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".bz2",
    ".7z",
    ".rar",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".o",
    ".a",
    ".pyc",
    ".pyo",
    ".whl",
    ".egg",
    ".mp3",
    ".mp4",
    ".avi",
    ".mov",
    ".wav",
    ".sqlite",
    ".db",
    ".bin",
}


def _walk_sources(root: Path, pattern: str | None) -> Iterator[Path]:
    if root.is_file():
        yield root
        return
    for folder, dirs, names in os.walk(root):
        current = Path(folder)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and visible(root, current / d))
        for name in sorted(names):
            file = current / name
            if not name.startswith(".") and (
                not pattern
                or file.match(pattern)
                or (pattern.startswith("**/") and file.match(pattern[3:]))
            ):
                yield file


class GrepFilesTool(Tool):
    @property
    def name(self) -> str:
        return "grep_files"

    @property
    def description(self) -> str:
        return (
            "Search file contents using a regex pattern. "
            "Returns matching lines with file paths and line numbers."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Regular expression pattern to search for.",
                },
                "path": {
                    "type": "string",
                    "description": "Directory or file to search in. Default: current directory.",
                },
                "glob": {
                    "type": "string",
                    "description": (
                        "Glob pattern to filter files (e.g., '*.py'). Default: all files."
                    ),
                },
                "case_insensitive": {
                    "type": "boolean",
                    "description": "Case-insensitive search. Default: false.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of matching lines. Default: 200.",
                },
            },
            "required": ["pattern"],
        }

    @property
    def is_read_only(self) -> bool:
        return True

    async def execute(
        self,
        pattern: str,
        path: str = ".",
        glob: str | None = None,
        case_insensitive: bool = False,
        max_results: int = 200,
        **_: Any,
    ) -> ToolResult:
        search_path = Path(path).expanduser().resolve()
        if not search_path.exists():
            return ToolResult.error(f"Path not found: {search_path}")

        flags = re.IGNORECASE if case_insensitive else 0
        try:
            regex = re.compile(pattern, flags)
        except re.error as e:
            return ToolResult.error(f"Invalid regex pattern: {e}")

        matches: list[str] = []
        files_searched = 0

        for file_path in _walk_sources(search_path, glob):
            if not file_path.is_file() or not visible(search_path, file_path):
                continue
            if file_path.suffix.lower() in BINARY_EXTENSIONS:
                continue

            files_searched += 1
            try:
                with file_path.open(encoding="utf-8", errors="replace") as stream:
                    for lineno, line in enumerate(stream, 1):
                        if regex.search(line):
                            rel = (
                                file_path.relative_to(search_path)
                                if search_path.is_dir()
                                else file_path.name
                            )
                            matches.append(f"{rel}:{lineno}: {line.rstrip()}")
                            if len(matches) >= max_results:
                                break
            except (PermissionError, OSError):
                continue

            if len(matches) >= max_results:
                break

        if not matches:
            return ToolResult.ok(f"No matches found ({files_searched} files searched)")

        result = "\n".join(matches)
        if len(matches) >= max_results:
            result += f"\n... (truncated at {max_results} results)"
        return ToolResult.ok(result, files_searched=files_searched, match_count=len(matches))


def _file_info(root: Path, name: str) -> ToolResult:
    """Look up a literal path or basename without reading file contents or following links."""
    try:
        path = workspace_path(root, name)
        relative = path.relative_to(root)
        if ".." in Path(name).parts or root / name != path or not relative.parts:
            raise ValueError
    except (OSError, RuntimeError, ValueError):
        return ToolResult.error("路径不在可查询范围内。", "path_rejected")
    candidates = []
    partial = False

    def inaccessible(_: OSError) -> None:
        nonlocal partial
        partial = True

    if Path(name).name != name:
        candidates.append(path)
    else:
        for count, (directory, dirs, files) in enumerate(os.walk(root, onerror=inaccessible)):
            if count >= 10000 or len(candidates) >= 50:
                partial = True
                break
            folder = Path(directory)
            dirs[:] = sorted(d for d in dirs if visible(root, folder / d))
            if name in files:
                candidates.append(folder / name)
    lines = []
    for candidate in candidates:
        try:
            if not visible(root, candidate) or not candidate.is_file():
                if candidate.is_symlink() or candidate.exists():
                    partial = True
                continue
            stat = candidate.stat()
            stamp = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
            lines.append(f"{candidate} · {stat.st_size} 字节 · 修改时间 {stamp}")
        except (OSError, ValueError, OverflowError):
            partial = True
    if not lines and partial:
        return ToolResult.error("搜索范围受限，无法确认目标文件是否存在。")
    if not lines:
        return ToolResult.ok(f"在工作区可见范围内未找到 {name}。", total=0)
    if partial:
        lines.append("搜索范围受限，仅列出已确认的匹配。")
    return ToolResult.ok("\n".join(lines), total=len(candidates), partial=partial)


class GlobFilesTool(Tool):
    @property
    def name(self) -> str:
        return "glob_files"

    @property
    def description(self) -> str:
        return "Find files matching a glob pattern. Returns file paths sorted by modification time."

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Glob pattern to match (e.g., '**/*.py', 'src/**/*.ts').",
                },
                "path": {
                    "type": "string",
                    "description": "Base directory to search from. Default: current directory.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results. Default: 200.",
                },
            },
            "required": ["pattern"],
        }

    @property
    def is_read_only(self) -> bool:
        return True

    async def execute(
        self,
        pattern: str,
        path: str = ".",
        max_results: int = 200,
        file_info: bool = False,
        **_: Any,
    ) -> ToolResult:
        base = Path(path).expanduser().resolve()
        if file_info:
            return await asyncio.to_thread(_file_info, base, pattern)
        if not base.exists():
            return ToolResult.error(f"Path not found: {base}")

        try:
            files = sorted(
                (f for f in base.glob(pattern) if visible(base, f)),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            files = [f for f in files if f.is_file()]
            total = len(files)
            truncated = files[:max_results]
            entries = [str(f.relative_to(base)) for f in truncated]
            result = "\n".join(entries) if entries else "(no matches)"
            if total > max_results:
                result += f"\n... ({total - max_results} more files)"
            return ToolResult.ok(result, total=total)
        except Exception as e:
            return ToolResult.error(f"Glob search failed: {e}")
