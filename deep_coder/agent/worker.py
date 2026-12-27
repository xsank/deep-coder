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
from deep_coder.agent.artifacts import svg_evidence
from deep_coder.agent.drafts import PART, PART_TOOL, Draft, DraftError
from deep_coder.agent.generation import check_verifier_path
from deep_coder.agent.prompt_context import clipped, compact_edit_call, context_allowance, edit_read
from deep_coder.agent.read_evidence import ReadEvidence
from deep_coder.agent.task import Observation, Task
from deep_coder.client import DeepSeekClient, OutputTruncated, strip_dsml
from deep_coder.config import Config
from deep_coder.display import print_file_diff, summarize_tool_args, summarize_tool_result
from deep_coder.models import ModelRole
from deep_coder.prompts.system import get_worker_prompt
from deep_coder.tool_commands import approval_details
from deep_coder.tools.base import TOOL_ERROR_CODES, DeepSeekTool, Tool, ToolRegistry
from deep_coder.tools.workspace import workspace_path

OnWorkerStatus = Optional[Callable[[str, str, str], Coroutine[Any, Any, None]]]
OnApprove = Optional[Callable[[str, str], Coroutine[Any, Any, bool | None]]]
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

    async def _lookup(self, task: Task, approve: OnApprove) -> str:
        tool = self.tool_registry.get("glob_files")
        if not tool or tool not in self.tool_registry.visible_tools() or not tool.is_read_only:
            task.denied = True
            task.mark_failed("本次未启用工作区文件查询")
            return task.error
        params = json.dumps({"pattern": task.file_target, "file_info": True}, ensure_ascii=False)
        if not self._should_auto_approve(tool) or not self.config.agent.auto_approve_reads:
            task.denied = True
            if not approve or await approve(tool.name, params) is not True:
                task.mark_failed("未授权查询文件信息")
                return task.error
            task.denied = False
        result = await self.tool_registry.dispatch(tool.name, params)
        if not result.success:
            task.mark_failed(result.content, "tool_error")
            return task.error
        task.used_tools.add(tool.name)
        task.evidence.append(f"glob_files {task.file_target}: success=True")
        task.observations.append(
            Observation(tool.name, task.file_target[:256], result.content[:800])
        )
        task.mark_completed(result.content)
        return result.content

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
        if task.goal == "lookup":
            outcome = await self._lookup(task, on_approve)
            if on_worker_status:
                await on_worker_status(task.id, task.status.value, task.error or "done")
            return outcome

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
        if task.allowed_tools is not None and task.goal != "analyze":
            system_prompt += (
                "\n仅可使用已提供的工具。必须取得真实工具结果，不能假定任务已完成。"
                "最终直接回答用户，说明具体依据及未验证的部分。"
            )
        if task.output_choices and not task.requires_change:
            system_prompt += f"\n前序任务实际生成了 {task.output_path}，请仅校验该文件。"
        if task.edit_paths:
            system_prompt += (
                "\n本任务须在同一轮内同步更新定义和各直接导入方。"
                "仅可精确编辑以下文件：" + "、".join(task.edit_paths) + "。"
            )
        if task.assigned_paths:
            system_prompt += (
                "\n其他文件由其他节点负责。仅修改分配给本节点的文件，完成后立即报告。"
                "本节点的写入范围为 " + "、".join(task.assigned_paths)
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
        if task.goal in ("analyze", "query", "verify"):
            system_prompt += "\n此节点无需文件改动，按实际工具证据回答。禁止写入。"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task.description},
        ]
        tools = self.tool_registry.to_openai_tools()
        if task.allowed_tools is not None:
            tools = [t for t in tools if t["function"]["name"] in task.allowed_tools]
        can_write = any(t["function"]["name"] == "write_file" for t in tools)
        root = self.tool_registry.root
        if (
            task.output_path
            and task.requires_change
            and not any(t["function"]["name"] in FILE_TOOLS for t in tools)
        ):
            task.denied = True
            task.mark_failed("生成文件需要本次操作授权。")
            return task.error
        if task.draft and (not can_write or task.output_path != task.draft.path):
            task.denied = True
            task.mark_failed("恢复草稿需要原目标和本次写入授权。")
            return task.error
        candidates: dict[str, Draft] = {}
        needs_read = False
        if task.output_path and can_write and not task.mutated:
            task.draft = task.draft or Draft.start(root, task.output_path)
            task.draft.check(root, task.output_path)
            if task.output_choices and not task.draft.parts and task.draft.ready is None:
                candidates = {
                    name: task.draft if name == task.draft.path else Draft.start(root, name)
                    for name in task.output_choices
                }
                needs_read = candidates[task.output_choices[0]].version != "absent"
                if needs_read and not any(t["function"]["name"] == "read_file" for t in tools):
                    task.denied = True
                    task.mark_failed("条件写入前需要读取原文件，请检查读取权限。")
                    return task.error
            messages[0]["content"] += task.draft.prompt(tuple(candidates))
            if needs_read:
                messages[0]["content"] += f"\n先用 read_file 检查 {task.output_choices[0]}。"
            elif candidates:
                messages[0]["content"] += f"\n{task.output_choices[0]} 不存在，不必试读。"
            tools.append(PART_TOOL)
        # Keep the same API mode for the entire tool-call history, including
        # turns after a successful write has cleared the in-memory draft.
        direct_output = bool(
            task.draft
            and task.draft.path.lower().endswith(".svg")
            and model_role == ModelRole.FLASH
            and self.config.agent.routing_mode == "auto"
        )
        prefix = task.description
        duplicate_parts = 0
        consecutive_clips = 0

        task_brief = task.description.replace("\n", " ")[:50]
        if len(task.description) > 50:
            task_brief += "..."

        initial: dict[str, str | None] = {}
        locations = ReadEvidence(
            self.tool_registry.root, "\n".join((requirements, task.description, task.context))
        )
        reads: dict[str, tuple[int, bytes]] = {}
        unchanged_reads = 0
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

            draft = task.draft
            assembled = bool(draft and draft.ready is not None)
            if draft and draft.segmented:
                messages[1] = {"role": "user", "content": prefix + draft.continuation()}
            available = [PART_TOOL] if draft and draft.segmented else tools
            if needs_read:
                available = [t for t in tools if t["function"]["name"] == "read_file"]
            try:
                response = (
                    draft.approval_call()
                    if draft and assembled
                    else await self.client.collect_stream(
                        messages=messages,
                        model_role=model_role,
                        tools=available or None,
                        direct_output=direct_output,
                    )
                )
            except OutputTruncated as exc:
                task.truncations += 1
                consecutive_clips += 1
                if (
                    not draft
                    or task.mutated
                    or task.remote_requested
                    or task.tool_errors
                    or consecutive_clips >= 2
                    or (exc.tool_names and exc.tool_names not in (("write_file",), (PART,)))
                ):
                    raise
                draft.segmented = True
                if self.checkpoint:
                    self.checkpoint()
                if on_worker_status:
                    await on_worker_status(task.id, "running", "输出达到长度上限，切换到短分段")
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "上一次输出达到长度限制，已丢弃不完整调用。仅使用 write_file_part，"
                            f"从第 {len(draft.parts) + 1} 段开始，每段控制在 600 字符以内。"
                            "复用已有读取结果，不要重复探查。"
                        ),
                    }
                )
                continue

            calls = response.get("tool_calls") or []
            if candidates and any(c["function"]["name"] in {PART, "write_file"} for c in calls):
                if needs_read or len(calls) != 1:
                    raise DraftError(
                        "请先单独读取原文件，再向一个已批准的候选文件写入。", "path_mismatch"
                    )
                try:
                    name = json.loads(calls[0]["function"]["arguments"])["file_path"]
                    path = workspace_path(root, name).relative_to(root).as_posix()
                    selected = candidates[path]
                except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
                    raise DraftError("写入必须使用计划中的候选路径。", "path_mismatch") from exc
                selected.check(root, name)
                selected.segmented = task.draft.segmented
                task.output_path = path
                task.draft = draft = selected
                candidates.clear()
                messages[0]["content"] += f"\n已选定输出 {path}，不得再切换文件。"
            if (draft and draft.segmented) or any(t["function"]["name"] == PART for t in calls):
                if not draft or len(calls) != 1 or calls[0]["function"]["name"] != PART:
                    raise DraftError("分段尚未完成，每轮仅允许一个完整的分段调用。")
                tc = calls[0]
                prior_count = len(draft.parts)
                full, notice = draft.stage(root, tc["function"]["arguments"])
                if full is None:
                    duplicate_parts = duplicate_parts + 1 if prior_count == len(draft.parts) else 0
                    if duplicate_parts >= 2:
                        raise DraftError("连续收到相同分段，已停止重复生成。")
                    consecutive_clips = 0
                    if self.checkpoint:
                        self.checkpoint()
                    if on_worker_status:
                        await on_worker_status(task.id, "running", notice)
                    # Only the current bounded draft window goes into the next
                    # request. Keep preceding read results and their tool IDs.
                    continue
                # Only a complete document becomes an ordinary approved write. No
                # draft tool is registered, so it cannot be dispatched on its own.
                assembled = True
                response = {
                    **response,
                    "tool_calls": [
                        {**tc, "function": {"name": "write_file", "arguments": draft.write(full)}}
                    ],
                }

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
                    if task.output_path and tool_name in self.tool_registry.hidden_tools:
                        task.denied = True
                        task.mark_failed("生成文件需要本次操作授权。")
                        return task.error
                    if task.allowed_tools is not None and tool_name not in task.allowed_tools:
                        task.denied = True
                        task.mark_failed(f"当前计划未授权 {tool_name}")
                        return task.error
                    if task.output_path and tool_name == "read_file" and not task.requires_change:
                        try:
                            name = json.loads(fn["arguments"])["file_path"]
                            valid = workspace_path(root, name) == root / task.output_path
                        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
                            valid = False
                        if not valid:
                            raise DraftError("校验必须读取本次已批准的目标文件。", "path_mismatch")
                    if task.file_target or (
                        (task.edit_paths or task.assigned_paths or task.output_path)
                        and tool_name in FILE_TOOLS
                    ):
                        root = self.tool_registry.root
                        try:
                            args = json.loads(fn["arguments"])
                            target = workspace_path(root, args["file_path"])
                            if task.output_path:
                                in_scope = target == root / task.output_path
                            elif task.edit_paths or task.assigned_paths:
                                in_scope = any(
                                    target == root / path
                                    for path in (task.edit_paths or task.assigned_paths)
                                )
                            else:
                                in_scope = target == workspace_path(root, task.file_target)
                        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
                            in_scope = False
                        if not in_scope:
                            if task.output_path:
                                raise DraftError("操作目标偏离已批准的生成路径。", "path_mismatch")
                            task.denied = True
                            task.mark_failed("操作目标超出了已批准的文件范围")
                            return task.error
                    expected = None
                    if task.output_path and tool_name in FILE_TOOLS:
                        if not task.draft and task.output_path.lower().endswith(".svg"):
                            raise DraftError("该图形已写入，请先复核现有改动。")
                        if task.draft:
                            task.draft.check(root, args["file_path"])
                            expected = root / task.draft.path, task.draft.version
                    if task.draft and tool_name == "write_file":
                        if (
                            len(response["tool_calls"]) != 1
                            and sum(
                                c["function"]["name"] in FILE_TOOLS for c in response["tool_calls"]
                            )
                            > 1
                        ):
                            raise DraftError("同一目标只允许一次完整写入。")
                        if set(args) != {"file_path", "content"}:
                            raise DraftError("完整写入不能附加分段参数，请改用 write_file_part。")
                        if not isinstance(args.get("content"), str):
                            raise DraftError("输出必须是完整文本。")
                        if task.output_path.lower().endswith(".svg"):
                            svg_evidence(
                                args.get("content") or "", requirements + "\n" + task.description
                            )
                    if tool_obj and tool_obj not in self.tool_registry.visible_tools():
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
                        if task.output_path:
                            check_verifier_path(
                                root, task, params["command"], params.get("cwd", ".")
                            )
                        if rule != "default":
                            auto = rule == "allow" and self.config.approval_policy in (
                                "auto",
                                "on-request",
                            )
                    pending_write = draft is not None and draft.ready is not None
                    if tool_obj and (
                        not auto or (task.resumed and tool_obj.requires_approval) or pending_write
                    ):
                        # A timeout during approval must not trigger a second request.
                        can_defer = bool(
                            tool_name == "write_file"
                            and task.draft
                            and on_approve
                            and not task.mutated
                            and not task.remote_requested
                            and not task.tool_errors
                            and len(response["tool_calls"]) == 1
                        )
                        if can_defer:
                            task.draft = task.draft.pending(args["content"])
                            if self.checkpoint:
                                self.checkpoint()
                        task.denied = not can_defer
                        try:
                            details = approval_details(self.config, tool_name, fn["arguments"])
                            approved = on_approve and await on_approve(tool_name, details)
                        except asyncio.CancelledError:
                            if can_defer:
                                task.mark_failed("写入审批已中断或超时。", "approval_pending")
                            else:
                                task.mark_failed("操作审批已取消或超时")
                            raise
                        except Exception:
                            if not can_defer:
                                raise
                            task.mark_failed("写入审批不可用。", "approval_pending")
                            return task.error
                        if can_defer and approved is None:
                            task.mark_failed("写入审批暂缓。", "approval_pending")
                            return task.error
                        if approved is not True:
                            task.denied = True
                            if can_defer:
                                task.draft = None
                            if tool_name == "write_file":
                                target = task.output_path or "文件"
                                task.mark_failed(f"未授权写入 {target}，已取消该操作")
                            else:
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
                        **({"expected": expected} if expected else {}),
                    )
                    task.pending_effect = ""
                    if result.error_code == "snapshot_conflict":
                        raise DraftError("写入前目标文件已改变，已停止覆盖。", "snapshot_conflict")
                    if result.success and task.draft and tool_name in FILE_TOOLS:
                        task.draft = None
                        tools = [t for t in tools if t["function"]["name"] != PART]
                    elif (
                        task.draft
                        and (task.draft.segmented or task.draft.ready is not None)
                        and not result.success
                    ):
                        raise DraftError("完整文件写入失败，未提交草稿。")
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
                            if task.draft and tool_name == "read_file":
                                unchanged_reads = (
                                    unchanged_reads + 1
                                    if last_reads.get(error_key) == digest
                                    else 0
                                )
                                if unchanged_reads >= 2:
                                    task.mark_failed(
                                        "已重复读取相同内容，停止无进展的生成。", "incomplete_draft"
                                    )
                                    return task.error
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
                        if (
                            needs_read
                            and result.success
                            and workspace_path(root, args["file_path"])
                            == root / task.output_choices[0]
                        ):
                            candidates[task.output_choices[0]].check(root, args["file_path"])
                            task.choice_preview = clipped(result.content, 480)
                            needs_read = False
                        locations.observe(
                            error_key, args.get("file_path"), None if result.success else label
                        )
                    code = (result.metadata or {}).get("exit_code")
                    if tool_name in (
                        "exec_shell",
                        "glob_files",
                        "list_files",
                        "grep_files",
                        "read_file",
                    ) and (
                        tool_name == "exec_shell" or (not task.requires_change and result.success)
                    ):
                        sample = result.content
                        subject = args_summary
                        if tool_name != "exec_shell" and isinstance(args, dict):
                            subject = args.get("file_path", args.get("path", "."))
                        key = self.config.model.api_key
                        if key:
                            sample = sample.replace(key, "[REDACTED]")
                            subject = subject.replace(key, "[REDACTED]")
                        task.observations.append(
                            Observation(tool_name, subject[:256], sample[:800], code)
                        )
                        del task.observations[:-12]
                        if self.checkpoint:
                            self.checkpoint()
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
                    if result.success and (
                        assembled or (task.output_choices and tool_name == "write_file")
                    ):
                        # An assembled write is the last action of this bounded
                        # generation. The reviewer still sees the verified net diff.
                        if task.tool_errors:
                            task.mark_failed("仍有未解决的工具失败。", "tool_error")
                            return task.error
                        if not task.changed_files:
                            task.mark_failed("写入后没有净变化。", "no_task_change")
                            return task.error
                        task.mark_completed(f"完整内容已写入 {task.output_path}，待独立复核。")
                        if on_status:
                            await on_status(task, "completed")
                        if on_worker_status:
                            await on_worker_status(task.id, "completed", "done")
                        return task.result
                    content = result.content
                    if task.draft and unchanged_reads and tool_name == "read_file":
                        content += "\n内容未变化，请复用结果并立即写入或开始分段。"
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
                if (
                    task.allowed_tools is not None
                    and not task.used_tools
                    and (task.goal != "analyze" or task.tools_needed)
                ):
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
