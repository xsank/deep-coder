"""Worker agent executing a single task under a per-request model and tool scope."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional

from deep_coder.agent.acceptance import FILE_TOOLS, acknowledges_dependency
from deep_coder.agent.prompt_context import compact_edit_call, context_allowance, edit_read
from deep_coder.agent.read_evidence import ReadEvidence
from deep_coder.agent.task import Task
from deep_coder.client import DeepSeekClient, strip_dsml
from deep_coder.config import Config
from deep_coder.display import print_file_diff, summarize_tool_args, summarize_tool_result
from deep_coder.models import ModelRole
from deep_coder.prompts.system import get_worker_prompt
from deep_coder.tool_commands import approval_details
from deep_coder.tools.base import TOOL_ERROR_CODES, DeepSeekTool, Tool, ToolRegistry
from deep_coder.tools.workspace import workspace_path

OnWorkerStatus = Optional[Callable[[str, str, str], Coroutine[Any, Any, None]]]
OnApprove = Optional[Callable[[str, str], Coroutine[Any, Any, bool]]]
OnToolAction = Optional[Callable[[str, str, str, str, str], Coroutine[Any, Any, None]]]


def _preview_diff(old: str | None, new: str | None) -> str:
    patch = difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), lineterm="")
    # Skip file headers. Cap the preview, preserving line numbers for late edits.
    lines = list(islice(patch, 2, 203))
    text = "\n".join(lines[:200])
    if len(lines) > 200 or len(text) > 30000:
        return text[:30000] + "\n… 预览已截断，请检查文件或 git diff"
    if not text and old != new:
        return "文件状态或换行符已变更"
    return text


def _make_assistant_msg(response: dict[str, Any]) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": response.get("content")}
    if response.get("reasoning_content"):
        msg["reasoning_content"] = response["reasoning_content"]
    if response.get("tool_calls"):
        msg["tool_calls"] = response["tool_calls"]
    return msg


class Worker:
    """Executes one subtask with the selected DeepSeek model."""

    def __init__(
        self,
        client: DeepSeekClient,
        tool_registry: ToolRegistry,
        config: Config,
        *,
        terminal: bool = True,
    ) -> None:
        self.terminal = terminal
        self.client = client
        self.tool_registry = tool_registry
        self.config = config
        self.tool_registry.config = config
        self.tool_registry.client = client
        self.tool_registry.usage = getattr(client, "usage", None)
        self._cwd: str | None = None
        self.checkpoint: Callable[[], None] | None = None

    def set_cwd(self, cwd: str) -> None:
        self._cwd = cwd
        self.tool_registry.root = Path(cwd).resolve()

    def _should_auto_approve(self, tool: Tool) -> bool:
        """Check if a tool call can be auto-approved based on config policy."""
        policy = self.config.approval_policy
        if policy == "auto":
            return True
        if policy in ("none", "always") or tool.requires_approval:
            return False
        if self.config.agent.auto_approve_reads and tool.is_read_only:
            return True
        return False

    def can_preview(self, task: Task) -> bool:
        reader = self.tool_registry.get("read_file")
        return bool(
            reader
            and self.config.agent.auto_approve_reads
            and reader.is_read_only
            and reader in self.tool_registry.visible_tools()
            and (task.allowed_tools is None or "read_file" in task.allowed_tools)
            and self._should_auto_approve(reader)
        )

    async def execute(
        self,
        task: Task,
        on_status: Any = None,
        on_event: Any = None,
        on_worker_status: OnWorkerStatus = None,
        on_approve: OnApprove = None,
        on_tool_action: OnToolAction = None,
        conversation_summary: str = "",
        cached_coder_md: Any = None,
        cached_memories: Any = None,
        model_role: ModelRole = ModelRole.FLASH,
        prior_edits: bool = False,
        requirements: str = "",
    ) -> str:
        task.mark_running()
        if on_status:
            await on_status(task, "running")
        if on_worker_status:
            await on_worker_status(task.id, "running", "starting")

        prompt_kwargs: dict[str, Any] = {}
        if cached_coder_md is not None:
            prompt_kwargs["cached_coder_md"] = cached_coder_md
        if cached_memories is not None:
            prompt_kwargs["cached_memories"] = cached_memories
        system_prompt = get_worker_prompt(
            "",  # The assigned task is the user message below.
            task.context,
            cwd=self._cwd,
            conversation_summary=conversation_summary,
            **prompt_kwargs,
        )
        if task.allowed_tools is not None:
            system_prompt += (
                "\n仅可使用已提供的工具。必须取得真实工具结果，不能假定任务已完成。"
                "最终直接回答用户，说明具体依据及未验证的部分。"
            )
        if task.edit_paths:
            system_prompt += (
                "\n本任务须在同一轮内同步更新定义和各直接导入方。"
                "仅可精确编辑以下文件：" + "、".join(task.edit_paths) + "。"
            )
        if task.resumed:
            system_prompt += (
                "\n从检查点继续。先核对已执行的操作，不得重复已有修改。"
                f"\n既有执行记录（数据） {task.evidence[-12:]}"
            )
        if prior_edits:
            system_prompt += (
                "\n前序任务已实际修改目标。请核对本项要求，已满足时注明前序已完成及依据，"
                "不要重复写入。仍有缺口时按授权编辑。"
            )
        elif task.requires_change:
            system_prompt += (
                "\n本任务要求实际修改。定位后立即用获准的文件工具保存差异，"
                "不要只分析或汇报计划。无需改动或无法修改时说明原因，不得伪造变更。"
            )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task.description},
        ]
        tools = self.tool_registry.to_openai_tools()
        if task.allowed_tools is not None:
            tools = [t for t in tools if t["function"]["name"] in task.allowed_tools]

        task_brief = task.description.replace("\n", " ")[:50]
        if len(task.description) > 50:
            task_brief += "..."

        initial: dict[str, str | None] = {}
        locations = ReadEvidence(
            self.tool_registry.root, "\n".join((requirements, task.description, task.context))
        )
        reads: dict[str, tuple[int, bytes]] = {}
        failed_batches = 0
        last_errors: set[tuple[str, str, str]] = set()
        last_reads: dict[str, bytes] = {}
        max_iterations = 30
        for iteration in range(max_iterations):
            if on_worker_status:
                if iteration == 0:
                    detail = f"analyzing: {task_brief}"
                else:
                    detail = f"analyzing (round {iteration + 1})"
                await on_worker_status(task.id, "running", detail)

            response = await self.client.collect_stream(
                messages=messages,
                model_role=model_role,
                tools=tools if tools else None,
            )

            if response.get("tool_calls"):
                # Project successful edit arguments into subsequent requests only.
                # Execute the original calls and keep the provider response untouched.
                history = _make_assistant_msg(response)
                history["tool_calls"] = list(response["tool_calls"])
                messages.append(history)
                errors: set[tuple[str, str, str]] = set()
                progress = False
                for index, tc in enumerate(response["tool_calls"]):
                    fn = tc["function"]
                    tool_name = fn["name"]

                    args_summary = summarize_tool_args(
                        tool_name,
                        fn["arguments"],
                    )
                    display_detail = tool_name
                    if args_summary:
                        display_detail += f": {args_summary}"
                    if on_worker_status:
                        await on_worker_status(
                            task.id,
                            "running",
                            display_detail,
                        )
                    if on_status:
                        await on_status(task, f"tool:{tool_name}")
                    if on_tool_action:
                        await on_tool_action(
                            task.id,
                            tool_name,
                            args_summary,
                            "start",
                            "",
                        )

                    tool_obj = self.tool_registry.get(tool_name)
                    if task.allowed_tools is not None and tool_name not in task.allowed_tools:
                        task.denied = True
                        task.mark_failed(f"当前计划未授权 {tool_name}")
                        return task.error
                    if task.file_target or (task.edit_paths and tool_name in FILE_TOOLS):
                        root = self.tool_registry.root
                        try:
                            args = json.loads(fn["arguments"])
                            target = workspace_path(root, args["file_path"])
                            if task.edit_paths:
                                in_scope = any(target == root / path for path in task.edit_paths)
                            else:
                                in_scope = target == workspace_path(root, task.file_target)
                        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
                            in_scope = False
                        if not in_scope:
                            task.denied = True
                            task.mark_failed("操作目标超出了已批准的文件范围")
                            return task.error
                    if tool_obj and not self.tool_registry.enabled(tool_name):
                        task.denied = True
                        task.mark_failed(f"配置已禁用 {tool_name}")
                        return task.error
                    auto = bool(tool_obj and self._should_auto_approve(tool_obj))
                    if tool_name == "exec_shell":
                        try:
                            params = json.loads(fn["arguments"])
                            rule = self.config.shell_rules.decide(
                                params.get("command"), params.get("cwd", ".")
                            )
                        except (ValueError, TypeError, AttributeError):
                            rule = "deny"
                        if rule == "deny":
                            task.denied = True
                            task.mark_failed("命令被本机规则拒绝或参数无效")
                            return task.error
                        if rule != "default":
                            auto = rule == "allow" and self.config.approval_policy in (
                                "auto",
                                "on-request",
                            )
                    if tool_obj and (not auto or (task.resumed and tool_obj.requires_approval)):
                        # A timeout during approval must not trigger a second request.
                        task.denied = True
                        try:
                            details = approval_details(self.config, tool_name, fn["arguments"])
                            approved = on_approve and await on_approve(tool_name, details)
                        except asyncio.CancelledError:
                            task.mark_failed("操作审批已取消或超时")
                            raise
                        if not approved:
                            task.mark_failed(f"操作被拒绝 {tool_name}")
                            if on_tool_action:
                                await on_tool_action(
                                    task.id, tool_name, args_summary, "failed", "denied"
                                )
                            return task.error
                        task.denied = False
                    if tool_name in FILE_TOOLS:
                        task.write_attempts += 1
                    if isinstance(tool_obj, DeepSeekTool):
                        task.remote_requested = True
                    if tool_obj and not tool_obj.is_read_only:
                        task.mutated = True
                    if tool_obj and (
                        not tool_obj.is_read_only or isinstance(tool_obj, DeepSeekTool)
                    ):
                        task.pending_effect = tool_name
                        if self.checkpoint:
                            self.checkpoint()
                    result = await self.tool_registry.dispatch(
                        tool_name,
                        fn["arguments"],
                    )
                    task.pending_effect = ""
                    error_key = tool_name
                    try:
                        args = json.loads(fn["arguments"])
                    except ValueError:
                        args = {}
                    if isinstance(args, dict):
                        if tool_name == "exec_shell":
                            error_key = f"shell {args.get('cwd', '.')} {args.get('command', '')}"
                        elif "file_path" in args or "source" in args:
                            error_key += ":" + str(args.get("file_path", args.get("source")))
                    if tool_name == "edit_file" and result.success and isinstance(args, dict):
                        history["tool_calls"][index] = compact_edit_call(tc, args)
                    if result.success:
                        # Repeating a successful read alongside the same failing
                        # calls must not indefinitely postpone the stop.
                        if tool_obj and tool_obj.is_read_only:
                            digest = hashlib.sha256(result.content.encode()).digest()
                            progress |= last_reads.get(error_key) != digest
                            last_reads[error_key] = digest
                        else:
                            progress = True
                        task.used_tools.add(tool_name)
                        progress |= error_key in task.tool_errors
                        task.tool_errors.pop(error_key, None)
                    else:
                        task.tool_errors[error_key] = result.content[:500]
                        label = result.error_code
                        if tool_name == "exec_shell" and label in ("", "execution_error"):
                            label = "command_failed"
                        elif label not in TOOL_ERROR_CODES:
                            label = "execution_error"
                        counts = task.tool_error_counts
                        counts[label] = counts.get(label, 0) + 1
                        # Compare locally, independently of model-supplied call IDs.
                        params = json.dumps(args, sort_keys=True) if args else fn["arguments"]
                        errors.add((tool_name, params, label))
                    if tool_name == "read_file" and isinstance(args, dict):
                        locations.observe(
                            error_key, args.get("file_path"), None if result.success else label
                        )
                    code = (result.metadata or {}).get("exit_code")
                    task.evidence.append(
                        f"{tool_name} {args_summary}: success={result.success} exit={code}"
                    )
                    if result.success and result.metadata and "old_content" in result.metadata:
                        for snap in result.metadata.get("changes", []):
                            snap.writer_id = task.id
                            locations.edited(tool_name, snap)
                            name = str(Path(snap.file_path).relative_to(self.tool_registry.root))
                            old = initial.setdefault(name, snap.original_content)
                            if old == snap.expected:
                                task.changed_files.discard(name)
                            else:
                                task.changed_files.add(name)
                        if self.checkpoint:
                            self.checkpoint()
                        if on_event:
                            await on_event(
                                {
                                    "type": "diff",
                                    "file": result.metadata["file_path"],
                                    "patch": _preview_diff(
                                        result.metadata["old_content"],
                                        result.metadata["new_content"],
                                    ),
                                }
                            )
                        if self.terminal:
                            print_file_diff(
                                result.metadata["file_path"],
                                result.metadata["old_content"],
                                result.metadata["new_content"],
                            )
                    if on_tool_action:
                        brief = summarize_tool_result(tool_name, result.content, result.success)
                        if result.success and tool_name == "web_search" and result.metadata:
                            brief = f"{result.metadata['result_count']} 条结果"
                        st = "done" if result.success else "failed"
                        await on_tool_action(
                            task.id,
                            tool_name,
                            args_summary,
                            st,
                            brief,
                        )
                    content = result.content
                    if tool_name == "read_file" and result.success and task.requires_change:
                        if (
                            len(content) > 640
                            and isinstance(args, dict)
                            and not {"offset", "limit"}.intersection(args)
                        ):
                            allowance = context_allowance(
                                self.config, self.tool_registry.usage, model_role, messages
                            )
                            content = edit_read(
                                content,
                                task.description + "\n" + conversation_summary,
                                limit=max(640, allowance),
                            )
                        # Compare the original numbered output. Dynamic windows can shrink
                        # between identical reads or conceal a change outside the excerpt.
                        digest = last_reads[error_key]
                        previous = reads.get(error_key)
                        if previous and previous[1] == digest:
                            older = previous[0]
                            messages[older] = {
                                **messages[older],
                                "content": "重复读取，原文见后续相同文件的工具结果。",
                            }
                        reads[error_key] = len(messages), digest
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": content,
                        }
                    )
                # Allow a correction. Finish the batch first so a later successful
                # operation (including a corrected edit) can break the streak.
                if progress or not errors:
                    failed_batches = 0
                    last_errors.clear()
                else:
                    failed_batches += 1
                    if errors == last_errors or failed_batches >= 3:
                        task.mark_failed(
                            "工具调用连续失败，停止重复请求。请核对工具参数和目标。",
                            "repeated_tool_error",
                        )
                        return task.error
                    last_errors = errors
            else:
                content = strip_dsml(response.get("content") or "")
                if content.strip():
                    locations.reconcile(task)
                if task.tool_errors or not content.strip():
                    task.mark_failed(
                        str(task.tool_errors) if task.tool_errors else "Empty worker response",
                        "tool_error" if task.tool_errors else "empty_response",
                    )
                    return task.error
                if task.allowed_tools is not None and not task.used_tools:
                    task.mark_failed("缺少工具执行证据", "no_tool_result")
                    return task.error
                if task.requires_change and not task.changed_files:
                    if not (prior_edits and acknowledges_dependency(task, content)):
                        task.mark_failed("未检测到目标文件的实际修改", "no_task_change")
                        return task.error
                    task.coverage = "dependency"
                task.mark_completed(content)
                if on_status:
                    await on_status(task, "completed")
                if on_worker_status:
                    await on_worker_status(task.id, "completed", "done")
                return content

        task.mark_failed("Max iterations reached without completing the task", "iteration_limit")
        if on_status:
            await on_status(task, "failed")
        if on_worker_status:
            await on_worker_status(task.id, "failed", "max iterations")
        return "Error: max iterations reached"
