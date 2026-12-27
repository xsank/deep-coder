"""Rich console output for Deep Coder — streaming, spinners, tool call visualization."""

from __future__ import annotations

import difflib
import json
import os
import shutil
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Any, Protocol

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text
from rich.theme import Theme

if TYPE_CHECKING:
    from deep_coder.config import Config

THEME = Theme(
    {
        "info": "cyan",
        "warning": "yellow",
        "error": "bold red",
        "success": "bold green",
        "tool": "magenta",
        "model.pro": "bold blue",
        "model.flash": "bold green",
        "dim": "dim white",
    }
)

console = Console(theme=THEME)


def print_banner(config: Config) -> None:
    from urllib.parse import urlparse

    from deep_coder import __version__

    agent = config.agent
    text = Text()
    text.append(f"Deep Coder  v{__version__}    ", style="bold bright_cyan")
    text.append(f"{urlparse(config.model.base_url).hostname}\n", style="dim")
    text.append(
        f"{agent.routing_mode} · {config.model.flash_model} / {config.model.pro_model}"
        f" · 最大并发 {agent.max_workers}\n"
    )
    text.append("/help 帮助    /cost 用量    /diff 改动    /exit 退出", style="dim")
    console.print(Panel(text, border_style="cyan", expand=False))


def print_error(message: str) -> None:
    console.print(Text("错误  " + message, style="error"))


def print_warning(message: str) -> None:
    console.print(Text("提示  " + message, style="warning"))


def print_info(message: str) -> None:
    console.print(Text(message, style="info"))


def print_success(message: str) -> None:
    console.print(Text(message, style="success"))


def print_tool_call(tool_name: str, status: str = "calling") -> None:
    icon = {"calling": "->", "completed": "OK", "failed": "XX"}.get(status, "->")
    style = {"calling": "tool", "completed": "success", "failed": "error"}.get(status, "tool")
    console.print(f"  [{style}][{icon}][/{style}] {tool_name}", highlight=False)


_EXT_TO_LEXER: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "cpp",
    ".cs": "csharp",
    ".swift": "swift",
    ".kt": "kotlin",
    ".sh": "bash",
    ".zsh": "bash",
    ".fish": "fish",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".html": "html",
    ".css": "css",
    ".scss": "scss",
    ".sql": "sql",
    ".md": "markdown",
    ".txt": "text",
    ".cfg": "ini",
    ".ini": "ini",
    ".dockerfile": "dockerfile",
    ".lua": "lua",
}


def print_file_diff(
    file_path: str,
    old_content: str | None,
    new_content: str | None,
    context_lines: int = 3,
) -> None:
    """Render a Claude-style inline diff with syntax-aware coloring."""
    short_path = file_path
    try:
        short_path = os.path.relpath(file_path)
    except ValueError:
        pass

    if old_content is None and new_content is not None:
        action = "Write"
    elif old_content is not None and new_content is None:
        action = "Delete"
    elif old_content == new_content:
        return
    else:
        action = "Update"

    old_lines = (old_content or "").splitlines(keepends=True)
    new_lines = (new_content or "").splitlines(keepends=True)

    # Exclude the two file headers by position. Code can also start with +++ or ---.
    diff = list(difflib.unified_diff(old_lines, new_lines, n=context_lines))[2:]
    added = sum(line.startswith("+") for line in diff)
    removed = sum(line.startswith("-") for line in diff)

    summary_parts: list[str] = []
    if added:
        summary_parts.append(f"Added {added} line{'s' if added != 1 else ''}")
    if removed:
        summary_parts.append(f"Removed {removed} line{'s' if removed != 1 else ''}")
    summary = ", ".join(summary_parts) if summary_parts else "No changes"

    console.print(f"\n  [bold bright_cyan]⏺ {action}[/bold bright_cyan]([cyan]{short_path}[/cyan])")
    console.print(f"  [dim]⎿  {summary}[/dim]")

    import re

    ext = os.path.splitext(file_path)[1].lower()
    lexer = _EXT_TO_LEXER.get(ext, "text")
    highlighter = Syntax("", lexer, theme="monokai", background_color="default")

    def _hl(code: str) -> Text:
        t = highlighter.highlight(code)
        t.rstrip()
        return t

    if not diff:
        return

    old_ln = 0
    new_ln = 0
    first_hunk = True

    for line in diff:
        line_text = line.rstrip("\n")

        if line.startswith("@@"):
            m = re.match(r"@@ -(\d+)", line)
            if m:
                old_ln = int(m.group(1))
                new_ln = old_ln
                match_new = re.search(r"\+(\d+)", line)
                if match_new:
                    new_ln = int(match_new.group(1))
            if not first_hunk:
                console.print("      [dim]...[/dim]")
            first_hunk = False
        elif line.startswith("-"):
            code = line_text[1:]
            rendered = Text(f"      {old_ln:>5d} - ", style="red")
            rendered.append_text(_hl(code))
            console.print(rendered)
            old_ln += 1
        elif line.startswith("+"):
            code = line_text[1:]
            rendered = Text(f"      {new_ln:>5d} + ", style="green")
            rendered.append_text(_hl(code))
            console.print(rendered)
            new_ln += 1
        else:
            code = line_text[1:] if line_text.startswith(" ") else line_text
            rendered = Text(f"      {new_ln:>5d}   ", style="dim")
            rendered.append_text(_hl(code))
            console.print(rendered)
            old_ln += 1
            new_ln += 1

    console.print()


def print_task_status(task_id: str | None, status: str) -> None:
    if status.startswith("tool:"):
        tool_name = status.split(":", 1)[1]
        prefix = f"  [{task_id}] " if task_id else "  "
        console.print(f"{prefix}[tool]{tool_name}[/tool]", highlight=False)
    elif status.startswith("plan:"):
        count = status.split(":", 1)[1]
        console.print(f"  [info]Plan created: {count}[/info]")
    elif status == "running":
        if task_id:
            console.print(f"  [dim]Worker started: {task_id}[/dim]")
    elif status == "completed":
        if task_id:
            console.print(f"  [success]Worker completed: {task_id}[/success]")
    elif status.startswith("failed"):
        msg = status.split(":", 1)[1] if ":" in status else ""
        if task_id:
            console.print(f"  [error]Worker failed: {task_id} — {msg}[/error]")


def _format_elapsed(seconds: float) -> str:
    """Format seconds as human-friendly time string."""
    if seconds < 60:
        return f"{seconds:.0f}s"
    m, s = divmod(int(seconds), 60)
    return f"{m}m {s}s"


_PHASE_STYLES: dict[str, tuple[str, str]] = {
    "planning": ("blue", "Pro"),
    "executing": ("yellow", "Flash"),
    "verifying": ("red", "Pro"),
    "reporting": ("green", "Pro"),
}


def print_phase(phase: str, detail: str = "") -> None:
    """Print a compact phase indicator — like Claude Code's step markers."""
    color, model = _PHASE_STYLES.get(phase, ("cyan", ""))
    model_tag = f" [dim]({model})[/dim]" if model else ""
    suffix = f"  [dim]{detail}[/dim]" if detail else ""
    console.print(f"\n  [{color}]●[/{color}] [bold]{phase.upper()}[/bold]{model_tag}{suffix}")


class ReasoningStreamDisplay:
    """Shows reasoning tokens in real-time with elapsed timer."""

    MAX_DISPLAY_CHARS = 200

    def __init__(self, phase: str = "planning", model: str = "Pro") -> None:
        self._model = model
        self._phase = phase
        self._start = 0.0
        self._tail = ""
        self._live: Live | None = None

    def _render(self) -> Text:
        elapsed = time.monotonic() - self._start
        t = _format_elapsed(elapsed)
        color, _ = _PHASE_STYLES.get(self._phase, ("cyan", "Pro"))
        model = self._model

        line = Text()
        line.append("\n  ")
        line.append("●", style=color)
        line.append(f" {self._phase.upper()}", style="bold")
        line.append(f" ({model})", style="dim")
        line.append(f"  {t}", style="dim")

        tail = self._tail
        if len(tail) > self.MAX_DISPLAY_CHARS:
            tail = "..." + tail[-self.MAX_DISPLAY_CHARS :]
        if tail:
            display_lines = tail.strip().split("\n")
            for dl in display_lines[-3:]:
                line.append("\n    ")
                line.append(dl.strip(), style="dim italic")
        return line

    async def start(self) -> None:
        self._start = time.monotonic()
        self._live = Live(
            get_renderable=self._render, console=console, refresh_per_second=4, transient=True
        )
        self._live.start()

    async def on_reasoning(self, token: str) -> None:
        # One extra character distinguishes a truncated tail from an exact fit.
        self._tail = (self._tail + token)[-self.MAX_DISPLAY_CHARS - 1 :]

    async def stop(self, interrupted: bool = False) -> None:
        if self._live:
            with suppress(Exception):
                self._live.stop()
            self._live = None
        elapsed = time.monotonic() - self._start
        t = _format_elapsed(elapsed)
        color, _ = _PHASE_STYLES.get(self._phase, ("cyan", "Pro"))
        model = self._model
        int_s = " [yellow]interrupted[/yellow]" if interrupted else ""
        console.print(
            f"\n  [{color}]●[/{color}] [bold]{self._phase.upper()}[/bold]"
            f" [dim]({model})[/dim]  [dim]{t}[/dim]{int_s}"
        )


def print_plan_summary(plan_desc: str, tasks: list[dict[str, str]]) -> None:
    """Print a compact plan overview — one line per task, no box."""
    console.print(Text("    " + plan_desc, style="dim"))
    for i, t in enumerate(tasks):
        branch = "└─" if i == len(tasks) - 1 else "├─"
        deps = f" (← {', '.join(t['deps'])})" if t.get("deps") else ""
        console.print(f"    {branch} {t['id']} {t['desc']}{deps}", markup=False)


def summarize_tool_args(tool_name: str, arguments_json: str) -> str:
    """Extract the key argument from a tool call for display."""
    try:
        args = json.loads(arguments_json) if arguments_json else {}
    except (json.JSONDecodeError, TypeError):
        return ""
    if tool_name in (
        "read_file",
        "ocr",
        "parse_document",
        "write_file",
        "edit_file",
        "multi_edit_file",
        "insert_text",
        "delete_file",
    ):
        return os.path.basename(args.get("file_path", ""))
    if tool_name == "move_file":
        src = os.path.basename(args.get("source", ""))
        dst = os.path.basename(args.get("destination", ""))
        return f"{src} → {dst}" if src else ""
    if tool_name == "exec_shell":
        cmd = args.get("command", "")
        return cmd[:50] + ("..." if len(cmd) > 50 else "")
    if tool_name == "grep_files":
        pat = args.get("pattern", "")
        glb = args.get("glob", "")
        s = f'"{pat}"'
        if glb:
            s += f" in {glb}"
        return s[:50]
    if tool_name == "glob_files":
        return args.get("pattern", "")[:50]
    if tool_name == "list_files":
        return args.get("path", ".")
    if tool_name == "git_commit":
        return args.get("message", "")[:40]
    if tool_name == "git_checkout":
        return args.get("branch", "")
    if tool_name == "web_search":
        return (args.get("query") or args.get("image_url", ""))[:50]
    if tool_name == "web_fetch":
        from urllib.parse import urlparse

        url = args.get("url", "")
        parsed = urlparse(url)
        return parsed.netloc or url[:50]
    return ""


def summarize_tool_result(
    tool_name: str,
    content: str,
    success: bool,
) -> str:
    """Create a brief summary of a tool result for display."""
    if not success:
        return "failed"
    if tool_name == "read_file":
        n = content.count("\n")
        return f"{n} lines" if n > 0 else "ok"
    if tool_name == "grep_files":
        n = content.count("\n")
        return f"{n} matches" if n > 0 else "0 matches"
    if tool_name in ("glob_files", "list_files"):
        n = content.count("\n")
        return f"{n} files" if n > 0 else "empty"
    if tool_name == "exec_shell":
        if "exit code:" in content.lower():
            return "error"
        return "ok"
    if tool_name == "web_search":
        n = content.count("\n\n") + 1 if content and content != "No results" else 0
        return f"{n} results"
    if tool_name in ("ocr", "parse_document"):
        return f"{len(content)} 字符"
    if tool_name == "web_fetch":
        return f"{len(content)} chars"
    return "ok"


class TaskProgressDisplay:
    """Compact inline progress for parallel task execution with animated header."""

    REFRESH_PER_SECOND = 4

    def __init__(self, detail: str = "", model: str = "Flash") -> None:
        self.model = model
        self._task_states: dict[str, dict[str, str]] = {}
        self._task_tool_history: dict[str, list[dict[str, str]]] = {}
        self._task_start_times: dict[str, float] = {}
        self._task_end_times: dict[str, float] = {}
        self._live: Live | None = None
        self._detail = detail
        self._start_time = 0.0

    def _task_line(self, tid: str, state: dict[str, str]) -> Text:
        status = state["status"]
        detail = state["detail"]
        if status in ("running", "retrying"):
            icon, color, info = "⟳", "yellow", detail or "analyzing"
        elif status == "completed":
            count = len(self._task_tool_history[tid])
            icon, color, info = "✓", "green", f"done ({count} tools)" if count else "done"
        elif status == "failed":
            icon, color, info = "✗", "red", detail or "failed"
        else:
            icon, color, info = "○", "dim", state["desc"] or "waiting"

        line = Text("    ")
        line.append(icon, style="dim" if color == "dim" else f"bold {color}")
        line.append(f" {tid}", style="cyan")
        line.append(f"  {info}", style=color)
        if tid in self._task_start_times:
            end = self._task_end_times.get(tid, time.monotonic())
            line.append("  " + _format_elapsed(end - self._task_start_times[tid]), style="dim")
        return line

    def _build_renderable(self) -> Text:
        elapsed = time.monotonic() - self._start_time
        n = int(elapsed / 0.5) % 3 + 1
        dots = "." * n
        t = _format_elapsed(elapsed)

        result = Text()
        result.append("  ")
        result.append("●", style="bold yellow")
        result.append(" EXECUTING", style="bold")
        result.append(f" ({self.model})", style="dim")
        if self._detail:
            result.append(f"  {self._detail}", style="dim")
        result.append(f"{dots:<3s}", style="dim")
        result.append(f"  {t}", style="dim")
        result.append("\n")

        for tid, state in self._task_states.items():
            result.append_text(self._task_line(tid, state))
            result.append("\n")
            if state["status"] in ("running", "retrying"):
                recent = self._task_tool_history[tid][-3:]
                for i, entry in enumerate(recent):
                    is_last = i == len(recent) - 1
                    branch = "└─" if is_last else "├─"
                    if entry["status"] == "running":
                        t_icon = "⟳"
                        t_style = "yellow"
                    elif entry["status"] == "done":
                        t_icon = "✓"
                        t_style = "green"
                    else:
                        t_icon = "✗"
                        t_style = "red"
                    line = entry["tool"]
                    if entry["args"]:
                        line += f": {entry['args']}"
                    if entry["result"]:
                        line += f" ({entry['result']})"
                    result.append(f"      {branch} ")
                    result.append(t_icon, style=t_style)
                    result.append(f" {line}", style="dim")
                    result.append("\n")

        return result

    async def add_tool_action(
        self,
        task_id: str,
        tool_name: str,
        args_summary: str,
        status: str,
        result_brief: str = "",
    ) -> None:
        """Record a tool action for display. status: start|done|failed."""
        history = self._task_tool_history.setdefault(task_id, [])
        if status == "start":
            history.append(
                {
                    "tool": tool_name,
                    "args": args_summary,
                    "status": "running",
                    "result": "",
                }
            )
        else:
            for entry in reversed(history):
                if entry["tool"] == tool_name and entry["status"] == "running":
                    entry["status"] = status
                    entry["result"] = result_brief
                    break

    async def start(self, tasks: list[Any]) -> None:
        self._start_time = time.monotonic()
        for t in tasks:
            self._task_states[t.id] = {
                "status": "pending",
                "desc": t.description[:40],
                "detail": "",
            }
            self._task_tool_history[t.id] = []
        self._live = Live(
            get_renderable=self._build_renderable,
            console=console,
            refresh_per_second=self.REFRESH_PER_SECOND,
            transient=True,
        )
        self._live.start()

    async def update(self, task_id: str, status: str, detail: str = "") -> None:
        if task_id in self._task_states:
            prev = self._task_states[task_id]["status"]
            self._task_states[task_id]["status"] = status
            if detail:
                self._task_states[task_id]["detail"] = detail
            if status in ("running", "retrying") and prev == "pending":
                self._task_start_times[task_id] = time.monotonic()
            if status in ("completed", "failed") and task_id not in self._task_end_times:
                self._task_end_times[task_id] = time.monotonic()

    def pause(self) -> None:
        if self._live:
            self._live.stop()

    def resume(self) -> None:
        if self._live:
            self._live.start()

    async def stop(self) -> None:
        elapsed = time.monotonic() - self._start_time
        t = _format_elapsed(elapsed)
        if self._live:
            with suppress(Exception):
                self._live.stop()
            self._live = None
        detail_s = f"  [dim]{self._detail}[/dim]" if self._detail else ""
        console.print(
            f"\n  [yellow]●[/yellow] [bold]EXECUTING[/bold]"
            f" [dim]({self.model})[/dim]{detail_s}  [dim]{t}[/dim]"
        )
        for tid, state in self._task_states.items():
            if state["status"] in ("completed", "failed"):
                console.print(self._task_line(tid, state))


def print_response(content: str) -> None:
    console.print()
    console.print(Markdown(content))
    console.print()


def print_help() -> None:
    help_text = """
**开发**
- `/review [文件|staged]` 审查改动 · `/commit [提示]` 生成提交说明并确认
- `/test [命令]` 运行测试 · `/fix <错误>` 分析并修复问题
- `/think <问题>` 深入讨论 · `/pr [分支]` 生成 PR 说明
- `/explain [文件:行号]` 解释代码 · `/init` 生成 CODER.md

**DeepSeek 工具**
- `/search 关键词` 搜索网页 · `/images 关键词或图片网址` 搜图 · `/fetch 网址` 读取网页
- `/ocr 文件` 识别原文 · `/parse 文件 -- 问题` 文档问答 · 在路径前加 `--layout` 保留图文布局
- 启动时用 `--web` 启用搜索和抓取，`--documents` 启用文件上传。工具按次或按页收费。

**会话与操作**
- `/mode [auto|economy|quality]` 查询或切换路由 · `/model` 上次选择和原因
- `/cost` 用量与人民币估算 · `/config` 配置
- `/checkpoints` 列出任务 · `/restore [ID]` 恢复 · `/rollback [ID]` 整体回滚文件
- `/context add 路径[:起始-结束|#符号]` 选择代码 · `/context list|remove|clear` 管理选择
- `/diff` 文件工具的累计改动 · `/undo` 撤销最后一次文件工具修改
- `/save [名称]` 保存对话 · `/resume [名称]` 列出或恢复对话
- `/compact` 压缩上下文 · `/clear` 清除对话和撤销记录
- `/remember <文本>` 保存记忆 · `/memory` 管理记忆
- `! 命令` 本机执行 · `/exit` 退出 · Esc 后按 Enter 换行 · Ctrl+C 中断
"""
    console.print(Markdown(help_text))


class StatusPanel(Protocol):
    """Optional refresh hook for skills that supply a usage display."""

    def refresh(self, force: bool = False) -> None: ...


class StreamPrinter:
    """Stream Markdown, retaining only the unprinted tail for live rendering."""

    _UPDATE_INTERVAL = 0.08

    def __init__(self, status_panel: StatusPanel | None = None) -> None:
        self._status_panel = status_panel
        self._live: Live | None = None
        self._last_update = 0.0
        self._committed: list[str] = []
        self._pending = ""

    @staticmethod
    def _open_fence_start(text: str) -> int | None:
        """Return the line offset of an unfinished Markdown code block."""
        start = None
        fence = ""
        pos = 0
        for line in text.split("\n"):
            stripped = line.lstrip(" ")
            if len(line) - len(stripped) <= 3:
                if start is None:
                    if stripped.startswith(("```", "~~~")):
                        char = stripped[0]
                        fence = char * (len(stripped) - len(stripped.lstrip(char)))
                        start = pos
                elif stripped.startswith(fence) and not stripped.lstrip(fence[0]).strip():
                    start = None
            pos += len(line) + 1
        return start

    @staticmethod
    def _has_open_fence(text: str) -> bool:
        return StreamPrinter._open_fence_start(text) is not None

    def _find_safe_split(self, pending: str) -> int:
        return self._open_fence_start(pending) or 0

    def _flush(self, length: int) -> None:
        if self._live:
            self._live.stop()
            self._live = None
        chunk, self._pending = self._pending[:length], self._pending[length:]
        if chunk:
            self._committed.append(chunk)
        if chunk.strip():
            console.print()
            console.print(Markdown(chunk))

    async def on_token(self, token: str) -> None:
        self._pending += token
        pending = self._pending
        if pending.count("\n") >= shutil.get_terminal_size().lines - 8 or len(pending) > 3000:
            # Print preceding lines once. Leave any open fence intact until it closes.
            split = self._open_fence_start(pending)
            if split is None and pending.rstrip(" \t").endswith("\n"):
                split = len(pending)
            if split:
                self._flush(split)
                return

        now = time.monotonic()
        if not self._live or now - self._last_update >= self._UPDATE_INTERVAL:
            self._last_update = now
            renderable = Markdown(pending) if pending.strip() else Text("")
            if self._live:
                self._live.update(renderable)
            else:
                self._live = Live(renderable, console=console, refresh_per_second=8, transient=True)
                self._live.start()
        if self._status_panel:
            self._status_panel.refresh()

    def get_content(self) -> str:
        return "".join(self._committed) + self._pending

    def finish(self) -> None:
        self._flush(len(self._pending))
        if self._committed:
            console.print()
