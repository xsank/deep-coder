"""CLI REPL for Deep Coder."""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import os
import subprocess
import sys
import time
import unicodedata
from contextlib import nullcontext
from pathlib import Path
from typing import Any, get_args

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys

from deep_coder.agent.checkpoints import COMMANDS
from deep_coder.agent.orchestrator import Orchestrator
from deep_coder.agent.routing import mode_command
from deep_coder.client import BudgetExceeded, DeepSeekClient
from deep_coder.config import GLOBAL_CONFIG_DIR, HISTORY_FILE, Config, RoutingMode
from deep_coder.display import (
    StatusPanel,
    StreamPrinter,
    console,
    print_banner,
    print_error,
    print_info,
    print_response,
    print_success,
    print_warning,
)
from deep_coder.reporting import measured
from deep_coder.skills import SkillRegistry, create_default_skills
from deep_coder.skills.base import SkillContext
from deep_coder.tool_commands import REMOTE_COMMANDS, run_remote_command
from deep_coder.tools.base import create_default_registry
from deep_coder.tools.shell import subprocess_env
from deep_coder.tools.workspace import workspace_path

SESSIONS_DIR = GLOBAL_CONFIG_DIR / "sessions"


def _create_key_bindings() -> KeyBindings:
    kb = KeyBindings()

    @kb.add(Keys.Escape, Keys.Enter)
    def _(event: Any) -> None:
        event.current_buffer.insert_text("\n")

    return kb


class SlashCompleter(Completer):
    """Autocomplete for slash commands — shows suggestions when typing /."""

    BUILTIN_COMMANDS: list[tuple[str, str]] = [
        ("/help", "查看帮助"),
        *((cmd, desc) for cmd, (_, desc) in REMOTE_COMMANDS.items()),
        ("/exit", "退出"),
        ("/clear", "清空对话和撤销记录"),
        ("/config", "查看生效配置"),
        ("/mode", "查看或切换 auto、economy、quality"),
        ("/model", "查看模型和上次任务的路由"),
        ("/cost", "查看用量和费用"),
        ("/compact", "压缩历史对话"),
        ("/diff", "查看文件改动"),
        ("/context", "选择文件、行范围或符号"),
        ("/checkpoints", "列出工作区任务检查点"),
        ("/restore", "恢复任务 [ID]"),
        ("/rollback", "回滚任务文件变更 [ID]"),
        ("/undo", "撤销上次文件修改"),
        ("/init", "生成项目说明"),
        ("/save", "保存会话"),
        ("/resume", "恢复会话"),
    ]

    def __init__(self, skills: SkillRegistry | None = None) -> None:
        self._entries: list[tuple[str, str]] = list(self.BUILTIN_COMMANDS)
        if skills:
            for skill in skills.list_skills():
                self._entries.append((skill.name, skill.description))

    def get_completions(self, document, complete_event):  # type: ignore[override]
        text = document.text_before_cursor.lstrip()
        if not text.startswith("/") or " " in text:
            return
        for cmd, desc in self._entries:
            if cmd.startswith(text):
                yield Completion(
                    cmd,
                    start_position=-len(text),
                    display=cmd,
                    display_meta=desc,
                )


class CommandHandler:
    """Handles all slash commands."""

    def __init__(
        self,
        orchestrator: Orchestrator,
        client: DeepSeekClient,
        config: Config,
        status_panel: StatusPanel | None = None,
        skills: SkillRegistry | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.client = client
        self.config = config
        self.status_panel = status_panel
        self.skills = skills

    async def handle(self, command: str) -> bool:
        """Dispatch a slash command. Returns True if the REPL should exit."""
        parts = command.strip().split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if cmd in COMMANDS:

            async def emit(token: str) -> None:
                console.print(token, markup=False, highlight=False)

            try:
                with measured(self.orchestrator, "cli") if cmd == "/restore" else nullcontext():
                    result = await self.orchestrator.workspace_command(cmd, arg, emit)
                if result:
                    await emit(result)
            except (KeyboardInterrupt, asyncio.CancelledError):
                print_warning("已中断，请通过 /checkpoints 查看任务记录。")
            except Exception as exc:
                print_error(str(exc))
            return False

        if cmd in REMOTE_COMMANDS:
            try:
                result = await run_remote_command(
                    self.orchestrator.tool_registry, cmd, arg, _ask_approval
                )
                if result.success:
                    console.print(result.content, markup=False, highlight=False)
                else:
                    print_error(result.content)
                if self.status_panel:
                    self.status_panel.refresh(force=True)
            except (KeyboardInterrupt, asyncio.CancelledError):
                print_warning("已中断。服务端可能仍在处理，请核对用量。")
            return False

        handler = {
            "/exit": self._cmd_exit,
            "/quit": self._cmd_exit,
            "/q": self._cmd_exit,
            "/help": self._cmd_help,
            "/clear": self._cmd_clear,
            "/config": self._cmd_config,
            "/mode": self._cmd_mode,
            "/model": self._cmd_model,
            "/cost": self._cmd_cost,
            "/compact": self._cmd_compact,
            "/diff": self._cmd_diff,
            "/undo": self._cmd_undo,
            "/init": self._cmd_init,
            "/save": self._cmd_save,
            "/resume": self._cmd_resume,
        }.get(cmd)

        if handler:
            try:
                return await handler(arg)
            except (OSError, ValueError) as exc:
                print_error(str(exc))
                return False

        if self.skills:
            skill = self.skills.get(cmd)
            if skill:
                if not self.config.has_api_key:
                    print_error("请先设置 DEEPSEEK_API_KEY。")
                    return False
                skill_ctx = SkillContext(
                    orchestrator=self.orchestrator,
                    client=self.client,
                    config=self.config,
                    status_panel=self.status_panel,
                    cwd=os.getcwd(),
                )
                try:
                    await skill.execute(arg, skill_ctx)
                except (KeyboardInterrupt, asyncio.CancelledError):
                    print_warning("\nInterrupted.")
                except Exception as e:
                    print_error(f"命令执行失败，{e}")
                return False

        print_warning(f"未知命令 {cmd}，输入 /help 查看可用命令。")
        return False

    async def _cmd_exit(self, _: str) -> bool:
        print_info("再见！")
        return True

    async def _cmd_help(self, _: str) -> bool:
        from deep_coder.display import print_help

        print_help()
        return False

    async def _cmd_clear(self, _: str) -> bool:
        self.orchestrator.clear_history()
        self.orchestrator.tool_registry.snapshots.clear()
        print_success("已清空对话和撤销记录。")
        return False

    async def _cmd_config(self, _: str) -> bool:
        c = self.config
        from urllib.parse import urlparse

        print_info("当前配置")
        await self._cmd_model("")
        console.print(f"  服务地址 {urlparse(c.model.base_url).hostname}", markup=False)
        console.print("  API Key 已配置" if c.has_api_key else "  缺少 API Key")
        console.print(f"  最大并发数 {c.agent.max_workers}")
        console.print(f"  温度 {c.model.temperature}")
        console.print(
            f"  Shell {c.shell_allowed} · 联网 {c.web_allowed} · 文件上传 {c.documents_allowed}"
            f" · 审批 {c.approval_policy}"
        )
        console.print(f"  会话预算预警线 ¥{c.agent.budget_cny}（0 表示关闭）")
        console.print("  独立验收命令 " + (c.agent.verify_command or "未设置"), markup=False)
        return False

    async def _cmd_mode(self, arg: str) -> bool:
        console.print(mode_command(self.config, arg), markup=False)
        return False

    async def _cmd_model(self, _: str) -> bool:
        console.print(self.orchestrator.model_summary(), markup=False)
        return False

    async def _cmd_cost(self, _: str) -> bool:
        u = self.client.usage
        console.print(f"本次会话共 {u.total_requests} 次模型调用，耗时 {u.elapsed_seconds:.0f} 秒")
        console.print(u.summary(), markup=False)
        if route := self.orchestrator.route_summary():
            console.print(f"上次任务 {route}", markup=False)
        return False

    async def _cmd_compact(self, _: str) -> bool:
        if not self.config.has_api_key:
            print_error("请先设置 DEEPSEEK_API_KEY。")
            return False
        n = len(self.orchestrator.conversation)
        print_info(f"正在压缩 {n} 条消息…")
        printer = StreamPrinter(status_panel=self.status_panel)
        await self.orchestrator.compact(on_token=printer.on_token)
        printer.finish()
        if self.status_panel:
            self.status_panel.refresh(force=True)
        print_success(f"已生成 {n} 条消息的摘要。")
        return False

    async def _cmd_diff(self, _: str) -> bool:
        tracker = self.orchestrator.tool_registry.snapshots
        diffs = tracker.get_diffs()
        if not diffs:
            print_info("当前会话没有文件工具改动。")
            return False
        for fpath, original, current in diffs:
            console.print(f"\n[bold]{fpath}[/bold]")
            old_lines = (original or "").splitlines(keepends=True)
            new_lines = (current or "").splitlines(keepends=True)
            diff = difflib.unified_diff(old_lines, new_lines, fromfile="before", tofile="after")
            diff_text = "".join(diff)
            if diff_text:
                from rich.syntax import Syntax

                console.print(Syntax(diff_text, "diff", theme="monokai"))
            else:
                console.print("  [dim](no changes)[/dim]")
        console.print()
        return False

    async def _cmd_undo(self, _: str) -> bool:
        tracker = self.orchestrator.tool_registry.snapshots
        reverted = tracker.undo_last()
        if reverted:
            print_success(f"已撤销 {reverted}")
        else:
            print_warning("没有可撤销的修改。")
        return False

    async def _cmd_init(self, _: str) -> bool:
        if not self.config.has_api_key:
            print_error("请先设置 DEEPSEEK_API_KEY。")
            return False
        cwd = os.getcwd()
        coder_md = Path(cwd) / "CODER.md"
        if coder_md.exists():
            print_warning("CODER.md 已存在，已保留原文件。")
            return False

        print_info("正在分析项目并生成 CODER.md…")
        printer = StreamPrinter(status_panel=self.status_panel)
        result = await self.orchestrator.process(
            "Analyze this project directory. Read key files (README, config, main source files). "
            "Then generate a CODER.md file in the project root that documents: "
            "1) Project overview, 2) Tech stack and dependencies, "
            "3) Directory structure, 4) Key conventions, "
            "5) Build/test/run commands. Keep it concise and useful for an AI coding assistant.",
            on_token=printer.on_token,
        )
        printer.finish()
        if self.status_panel:
            self.status_panel.refresh(force=True)
        if not coder_md.exists():
            print_response(result)
        else:
            print_success(f"已生成 {coder_md}")
        return False

    async def _cmd_save(self, name: str) -> bool:
        SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        session_name = name.strip() or f"session-{int(time.time())}"
        session_file = _session_file(session_name)
        data = {
            "name": session_name,
            "cwd": os.getcwd(),
            "timestamp": time.time(),
            "conversation": self.orchestrator.export_conversation(),
        }
        session_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        print_success(f"会话已保存到 {session_file}")
        return False

    async def _cmd_resume(self, name: str) -> bool:
        SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        if not name.strip():
            sessions = sorted(
                SESSIONS_DIR.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if not sessions:
                print_warning("没有已保存的会话。")
                return False
            console.print("[bold]Saved sessions:[/bold]")
            for i, s in enumerate(sessions[:10]):
                data = json.loads(s.read_text())
                ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(data.get("timestamp", 0)))
                n_msgs = len(data.get("conversation", []))
                console.print(f"  {s.stem:30s}  {ts}  ({n_msgs} messages)")
            console.print("\nUsage: /resume <session-name>")
            return False

        session_file = _session_file(name.strip())
        if not session_file.exists():
            print_error(f"找不到会话 {name}")
            return False

        data = json.loads(session_file.read_text())
        if data.get("cwd") != os.getcwd():
            raise ValueError("会话属于其他工作区，请切换目录后再恢复。")
        self.orchestrator.import_conversation(data.get("conversation", []))
        n = len(data.get("conversation", []))
        print_success(f"已恢复会话 {name}，共 {n} 条消息")
        return False


def _session_file(name: str) -> Path:
    path = SESSIONS_DIR / f"{name}.json"
    if path.parent != SESSIONS_DIR or path.is_symlink():
        raise ValueError("会话名称不能包含路径。")
    return path


async def _confirm(prompt: str) -> str:
    try:
        return (await PromptSession().prompt_async(prompt)).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _approval_text(text: str) -> str:
    # Keep model-provided content on one escaped line, including terminal controls.
    quoted = json.dumps(text, ensure_ascii=False)
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in quoted)


async def _ask_write_approval(name: str, content: str) -> bool | None:
    try:
        path = workspace_path(Path.cwd().resolve(), name)
        action = "覆盖已有文件" if path.exists() else "新建文件"
        size = len(content.encode("utf-8"))
    except (OSError, RuntimeError, ValueError):
        print_warning("无法核对写入目标，已取消。")
        return False
    label = _approval_text(name)
    preview = content if len(content) <= 500 else content[:320] + " … 已省略 … " + content[-140:]
    console.print(f"写入预览 · {_approval_text(preview)}", markup=False, highlight=False)
    while True:
        console.print(f"{action} {label} · {size:,} 字节", markup=False, highlight=False)
        answer = (
            unicodedata.normalize(
                "NFKC", await _confirm("写入此文件 Allow? [y]允许 [v]全文 [n]拒绝 [回车]暂缓 ")
            )
            .strip()
            .lower()
        )
        if answer in ("y", "yes", "是", "同意", "允许", "确认"):
            return True
        if answer in ("n", "no", "否", "拒绝", "取消", "不同意"):
            return False
        if not answer:
            return None
        if answer in ("v", "view", "全文"):
            for line in content.split("\n"):
                console.print(_approval_text(line), markup=False, highlight=False)
        else:
            print_warning("未识别输入，尚未写入。请输入 y、v 或 n。")


async def _ask_approval(tool_name: str, arguments: str) -> bool | None:
    console.print(f"需要授权 Approval required · {tool_name}", markup=False)
    try:
        args = json.loads(arguments)
    except ValueError:
        return False
    if tool_name == "write_file":
        if (
            not isinstance(args, dict)
            or set(args) != {"file_path", "content"}
            or not all(isinstance(value, str) for value in args.values())
        ):
            return False
        return await _ask_write_approval(args["file_path"], args["content"])
    console.print(json.dumps(args, ensure_ascii=False, indent=2), markup=False, highlight=False)
    answer = await _confirm("允许本次操作 Allow? [y/N] ")
    return answer.lower() in ("y", "yes", "是", "同意")


async def _ask_plan_approval(plan_desc: str, tasks_info: list[dict[str, Any]]) -> str:
    answer = await _confirm(
        "批准计划 Approve this plan? [y]同意 [e]修改 [N]拒绝，操作另按权限审批 "
    )
    if answer.lower() in ("y", "yes", "是", "同意"):
        return "yes"
    if answer.lower() in ("e", "edit", "修改"):
        return await _confirm("请输入修改意见 > ") or "no"
    print_warning("计划已拒绝。")
    return "no"


_INTERACTIVE_CMDS = frozenset(
    {
        "vim",
        "vi",
        "nvim",
        "nano",
        "emacs",
        "emacsclient",
        "less",
        "more",
        "man",
        "htop",
        "top",
        "btop",
        "ssh",
        "tmux",
        "screen",
    }
)


def _is_interactive_command(command: str) -> bool:
    for token in command.split():
        if "=" in token:
            continue
        return os.path.basename(token) in _INTERACTIVE_CMDS
    return False


async def _run_shell_command(command: str) -> None:
    """Execute a shell command and display output inline."""
    console.print(f"  [dim]$[/dim] {command}")
    loop = asyncio.get_event_loop()

    if _is_interactive_command(command):
        try:
            returncode = await loop.run_in_executor(
                None,
                lambda: subprocess.run(command, shell=True, env=subprocess_env()).returncode,
            )
            if returncode != 0:
                console.print(f"  [dim]exit code {returncode}[/dim]")
        except Exception as e:
            print_error(f"Shell error: {e}")
        return

    try:
        result = await loop.run_in_executor(
            None,
            lambda: subprocess.run(
                command,
                shell=True,
                capture_output=True,
                env=subprocess_env(),
                text=True,
                timeout=120,
            ),
        )
        if result.stdout:
            console.print(result.stdout, end="", highlight=False)
        if result.stderr:
            console.print(f"[dim]{result.stderr}[/dim]", end="", highlight=False)
        if result.returncode != 0:
            console.print(f"  [dim]exit code {result.returncode}[/dim]")
    except subprocess.TimeoutExpired:
        print_error("Command timed out (120s limit).")
    except Exception as e:
        print_error(f"Shell error: {e}")


_DOUBLE_CTRL_C_WINDOW = 2.0


async def _run_repl(config: Config) -> None:
    GLOBAL_CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    client = DeepSeekClient(config)
    try:
        await _prompt_loop(config, client)
    finally:
        await client.aclose()


async def _prompt_loop(config: Config, client: DeepSeekClient) -> None:
    tool_registry = create_default_registry()
    orchestrator = Orchestrator(client, config, tool_registry, persist=True)
    orchestrator.set_cwd(os.getcwd())
    orchestrator.set_approve_handler(_ask_approval)
    orchestrator.set_plan_approval_handler(_ask_plan_approval)

    skills = create_default_skills()
    cmd_handler = CommandHandler(orchestrator, client, config, skills=skills)
    completer = SlashCompleter(skills)

    session: PromptSession = PromptSession(
        history=FileHistory(str(HISTORY_FILE)),
        key_bindings=_create_key_bindings(),
        completer=completer,
        complete_while_typing=True,
        multiline=False,
    )

    print_banner(config)

    if not config.has_api_key:
        print_warning("未配置 DeepSeek 密钥，请设置 DEEPSEEK_API_KEY 后重新启动。")

    last_interrupt = 0.0

    while True:
        try:
            user_input = await session.prompt_async(
                "you> ",
            )
            last_interrupt = 0.0
        except KeyboardInterrupt:
            now = time.time()
            if now - last_interrupt < _DOUBLE_CTRL_C_WINDOW:
                print_info("\n再见！")
                break
            last_interrupt = now
            print_warning("\nPress Ctrl+C again to exit.")
            continue
        except EOFError:
            print_info("\n再见！")
            break

        text = user_input.strip()
        if not text:
            continue

        if text.startswith("/"):
            should_exit = await cmd_handler.handle(text)
            if should_exit:
                break
            continue

        if text.startswith("!"):
            if not config.shell_allowed:
                print_error("Shell 已禁用")
                continue
            shell_cmd = text[1:].strip()
            if shell_cmd:
                if config.shell_rules.decide(shell_cmd) == "deny":
                    print_error("命令被本机规则拒绝")
                    continue
                await _run_shell_command(shell_cmd)
            else:
                print_warning("Usage: ! <command>  (e.g. ! ls -la)")
            continue

        if not config.has_api_key:
            print_error("请设置 DEEPSEEK_API_KEY 后重新启动。")
            continue

        printer = StreamPrinter()
        try:
            with measured(orchestrator, "cli"):
                result = await orchestrator.process(text, on_token=printer.on_token)
            printer.finish()

            if not printer.get_content() and result:
                print_response(result)

        except (KeyboardInterrupt, asyncio.CancelledError):
            printer.finish()
            print_warning("\nInterrupted.")
            last_interrupt = time.time()
        except BudgetExceeded as exc:
            printer.finish()
            console.print(str(exc), markup=False)
            console.print(client.usage.summary(), markup=False)
        except Exception as e:
            printer.finish()
            print_error(f"请求失败，{e}")


def main() -> None:
    """Entry point for the CLI."""
    if len(sys.argv) > 1 and sys.argv[1] in ("exec", "stats"):
        from deep_coder.execution import main as execute

        raise SystemExit(execute(sys.argv[1:]))
    if "--help" in sys.argv or "-h" in sys.argv:
        console.print("用法  deep-coder [选项]", markup=False)
        console.print()
        console.print("基于 DeepSeek 的中文编程助手")
        console.print()
        console.print("  exec 任务       无交互执行，详见 deep-coder exec --help")
        console.print("  stats           本机执行统计，详见 deep-coder stats --help")
        console.print("  --mode MODE    路由模式 auto（默认）、economy 或 quality")
        console.print("  --web          为本次会话启用搜索与网页抓取")
        console.print("  --documents    为本次会话启用文件解析与 OCR")
        console.print("  --doctor       检查本地配置，无网络请求")
        console.print("  -h, --help     查看帮助")
        console.print("  --version      查看版本")
        console.print("  --serve        启动本机 IDE 服务")
        console.print("  --port PORT    服务端口（默认 9120）")
        console.print("  --host HOST    本机监听地址（默认 127.0.0.1）")
        console.print()
        console.print("可用环境变量")
        console.print("  DEEP_CODER_MODE        路由模式，可用 --mode 覆盖")
        console.print("  DEEPSEEK_API_KEY       DeepSeek 密钥")
        console.print("  DEEPSEEK_BASE_URL      服务地址（默认 https://api.deepseek.com）")
        console.print("  DEEPSEEK_PRO_MODEL     Pro 模型（默认 deepseek-v4-pro）")
        console.print("  DEEPSEEK_FLASH_MODEL   Flash 模型（默认 deepseek-flash）")
        return

    if "--version" in sys.argv:
        from deep_coder import __version__

        console.print(f"deep-coder {__version__}")
        return

    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--mode", type=str.lower, choices=get_args(RoutingMode))
    args, _ = parser.parse_known_args()
    try:
        config = Config.load(web="--web" in sys.argv, documents="--documents" in sys.argv)
    except (OSError, ValueError) as exc:
        print_error(f"配置读取失败，请检查 TOML 格式和字段范围（{type(exc).__name__}）")
        raise SystemExit(2) from None

    if args.mode:
        config.agent.routing_mode = args.mode

    if "--doctor" in sys.argv:
        print_banner(config)
        console.print(f"工作区 {Path.cwd()}", markup=False)
        console.print("DEEPSEEK_API_KEY 已配置" if config.has_api_key else "缺少 DEEPSEEK_API_KEY")
        console.print(
            f"Shell {config.shell_allowed} · 联网 {config.web_allowed}"
            f" · 文件上传 {config.documents_allowed} · 审批 {config.approval_policy}"
        )
        raise SystemExit(0 if config.has_api_key else 1)

    if "--serve" in sys.argv:
        port = 9120
        host = "127.0.0.1"
        if "--port" in sys.argv:
            idx = sys.argv.index("--port")
            if idx + 1 < len(sys.argv):
                port = int(sys.argv[idx + 1])
        if "--host" in sys.argv:
            idx = sys.argv.index("--host")
            if idx + 1 < len(sys.argv):
                host = sys.argv[idx + 1]
        from deep_coder.server import run_server

        run_server(config, host=host, port=port)
        return

    try:
        asyncio.run(_run_repl(config))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
