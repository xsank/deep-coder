"""Bind a concrete generation request to approved paths and validate its artifacts."""

from __future__ import annotations

import re
from pathlib import Path

from deep_coder.agent.acceptance import FILE_TOOLS, _file_scope, conditional_outputs
from deep_coder.agent.drafts import DraftError
from deep_coder.agent.intent import asks_location, operations
from deep_coder.agent.routing import _FILES
from deep_coder.agent.task import Plan, Task
from deep_coder.tools.workspace import workspace_path

_CREATE = re.compile(
    r"生成|创作|绘制|绘画|画一|画个|画\s*svg|svg.{0,12}画|新建|创建|重写|编写|"
    r"写一个|写一份|写出|另存为|保存为|输出到|"
    r"\b(?:generate|draw|create|rewrite|compose|write)\b",
    re.I,
)
_READ_ONLY = re.compile(
    r"不要(?:写|生成|绘制)|如何|怎么|仅分析|(?:^|\n)(?:请)?解释|禁止写|无需修改|不写入|不保存|"
    r"\b(?:how|explain|(?:do not|don't|never) (?:write|save|create|generate))\b",
    re.I,
)
_EDITORS = {"write_file", "edit_file", "multi_edit_file", "insert_text"}
_NO_FILE = re.compile(
    r"只(?:返回|输出|展示)|不要保存|无需保存|无需写入|不落盘|\b(?:in chat|without saving)\b", re.I
)


def generation_requested(text: str) -> bool:
    if (
        asks_location(text)
        and not re.search(r"[，,；;]|然后|并且|\band then\b", text)
        and (
            re.search(
                r"生成到哪|在哪.*生成|生成的|生成在|保存到哪|创建在|创建的|写入到哪|"
                r"生成了|生成时间|where\b",
                text,
                re.I,
            )
        )
    ):
        return False
    if re.search(r"只读|\bread.only\b", text, re.I) and not _outputs(text):
        return False
    return bool(
        _CREATE.search(operations(text)) and not (_READ_ONLY.search(text) or _NO_FILE.search(text))
    )


def file_generation(text: str) -> bool:
    return generation_requested(text) and bool(
        _FILES.search(text) or re.search(r"文件|svg|html|markdown|\bfile\b", text, re.I)
    )


def planning_hint(text: str) -> str:
    if not generation_requested(text):
        return ""
    hint = (
        "\n生成文件时，使用工作区相对路径，每个输出文件安排一个 write_file 节点。"
        "用户未指定文件名时优先选择未占用的文件名，提出一个确定的输出供确认。"
        "不要自行安排覆盖已有文件或提供多个备用名。输入参考文件与输出分开标明。"
        "分段生成也只建一个写入节点，执行时可调用内置 write_file_part 暂存。"
        "禁止创建中间文件或单独安排拼接任务。"
        "如用户另有命令检查要求，安排为依赖写入成功的独立节点。"
    )
    if "svg" in text.lower():
        hint += "SVG 保存后系统会检查 XML、根节点并统计元素和字节数，无需另建 Shell 节点重复检查。"
    return hint


def drawing_plan(request: str) -> Plan | None:
    """Local plan for an explicit, standalone drawing. Keep normal plan approval and review."""
    if not generation_requested(request) or re.search(
        r"参考|根据|基于|读取|依据|运行|命令|执行|测试|检查|校验|验证|脚本生成|脚本绘制|"
        r"规划|分步|修改|编辑|替换|改为|重写|覆盖|转换|联网|上传|下载|嵌入|集成|"
        r"\b(?:read|from|using|run|command|check|verify|test|replace|edit|convert|scripted)\b",
        request,
        re.I,
    ):
        return None
    names = _names(request)
    if len(names) != 1 or not re.search(r"绘制|画|\bdraw\b", request, re.I):
        return None
    path = names.pop()
    if path.suffix.lower() != ".svg" or path.is_absolute() or ".." in path.parts:
        return None
    return Plan(
        f"绘制并保存 {path}，校验 SVG 结构", [Task("draw", request, tools_needed=["write_file"])]
    )


def _writing(task: Task) -> bool:
    if task.tools_needed:
        return bool(
            _EDITORS.intersection(task.tools_needed) or "write_file_part" in task.tools_needed
        )
    return bool(
        generation_requested(task.description)
        or re.search(r"写入|保存到|write_file|edit_file", task.description)
        or _outputs(task.description)
    )


def _names(text: str) -> set[Path]:
    return {Path(m) for m in _FILES.findall(text)}


def _outputs(text: str) -> set[Path]:
    targets, explicit, protected = _file_scope(text)
    return targets - protected if explicit else set()


def _canonical(root: Path, name: Path) -> str:
    try:
        target = workspace_path(root, str(name))
        if root / name != target:
            raise ValueError
        return target.relative_to(root).as_posix()
    except (ValueError, TypeError, OSError, RuntimeError) as exc:
        raise DraftError("生成目标超出工作区或路径不一致，请核对文件名。", "path_mismatch") from exc


def bind_outputs(request: str, first: Plan, plan: Plan, root: Path) -> None:
    """Reconstruct scope from the first approved plan, even on follow-up/restore."""
    if not generation_requested(request):
        return
    requested, explicit, protected = _file_scope(request)
    outputs = set()
    writers = [task for task in first.tasks if _writing(task)]
    choice = conditional_outputs(writers[0].description) if len(writers) == 1 else ()
    if choice and _file_scope(writers[0].description)[2]:
        raise DraftError("不能把只读参考文件作为可覆盖的候选目标。", "path_mismatch")
    for task in writers:
        paths = _outputs(task.description) or _names(task.description)
        if len(paths) == 1 or choice:
            outputs.update(paths)
    if not outputs:
        outputs = _outputs(first.description) or _names(first.description)
    if explicit:
        outputs = requested - protected
        if not outputs:
            raise DraftError("输出文件同时被指定为只读，请核对后重试。", "path_mismatch")
    elif len(requested) == 1 and not re.search(
        r"参考|根据|基于|读取|引用|依据|\b(?:from|using|read|reference|for)\b",
        request,
        re.I,
    ):
        outputs = requested
    if not outputs:
        return
    allowed = {_canonical(root, p) for p in outputs}
    options = tuple(_canonical(root, p) for p in choice)
    if options and set(options) == allowed:
        if len(allowed) != 2 or len({Path(p).parent for p in options}) != 1:
            raise DraftError("条件生成需要同一目录下两个不同的候选文件。", "path_mismatch")
        if explicit and len(requested) > 1:
            raise DraftError("用户要求生成多个文件，不能把多个目标合并成二选一。", "path_mismatch")
        if plan is not first:
            # Never reopen the unused destination during a follow-up.
            selected = writers[0].output_path
            if selected not in allowed:
                raise DraftError("尚未选定生成目标。", "path_mismatch")
            allowed = {selected}
    if {root / p for p in protected} & {root / a for a in allowed}:
        raise DraftError("生成目标包含用户要求保持不变的文件。", "path_mismatch")
    basenames = {Path(p).name for p in allowed}
    for name in _outputs(plan.description):
        if name.name in basenames and _canonical(root, name) not in allowed:
            raise DraftError("计划摘要与已批准的生成路径不一致。", "path_mismatch")
    for task in plan.tasks:
        if task.allowed_tools is not None and not task.output_path:
            continue
        writing = _writing(task)
        names = _names(task.description)
        if writing:
            names = _outputs(task.description) or names
        if not names and not task.tools_needed and len(plan.tasks) == 1:
            writing = True
        # Keep unrelated references out of the write scope. Never repair an
        # out-of-workspace path by taking its basename.
        chosen = set()
        for name in names:
            if writing or name.name in basenames:
                relative = _canonical(root, name)
                if relative in allowed:
                    chosen.add(relative)
                elif name.name in basenames or (writing and len(names) == 1):
                    raise DraftError(
                        "计划中的目标与原始生成路径不一致，已停止执行。", "path_mismatch"
                    )
        if not writing:
            task.allowed_tools = (
                frozenset(
                    task.tools_needed or ["read_file", "list_files", "grep_files", "glob_files"]
                )
                - FILE_TOOLS
            )
            if "exec_shell" in task.allowed_tools and not task.depends_on and chosen:
                raise DraftError("生成文件需要文件工具，不能通过 Shell 写入。", "path_mismatch")
            if (
                plan is first
                and options
                and set(options) == allowed
                and writers[0].id in task.depends_on
                and (chosen or not names)
            ):
                task.output_choices = options
                chosen = {writers[0].output_path or options[0]}
            if len(chosen) == 1 and task.depends_on:
                task.output_path = next(iter(chosen))
                task.allowed_tools = frozenset(
                    {"read_file", "exec_shell"}
                    if "exec_shell" in task.tools_needed
                    else {"read_file"}
                )
            continue
        if not names and len(allowed) == 1:
            chosen = allowed
        if len(chosen) == 2 and plan is first and set(options) == chosen and task is writers[0]:
            task.output_choices = options
            pinned = task.changed_files or ({task.draft.path} if task.draft else {options[0]})
            if len(pinned) != 1 or not pinned <= chosen:
                raise DraftError("恢复的生成目标与已批准的候选不一致。", "path_mismatch")
            chosen = pinned
        if len(chosen) != 1:
            raise DraftError("请为每个生成任务指定一个明确的输出文件。", "path_mismatch")
        task.output_path = next(iter(chosen))
        task.requires_change = True
        task.allowed_tools = (
            frozenset({"read_file", "write_file"})
            if task.output_choices or task.output_path.lower().endswith(".svg")
            else frozenset({"read_file", *_EDITORS})
        )
        if task.draft and task.output_path != task.draft.path:
            raise DraftError("草稿目标与原始计划不一致。", "path_mismatch")


def check_verifier_path(root: Path, task: Task, command: str, cwd: str) -> None:
    """Catch explicit target drift in a check, without pretending to sandbox the shell."""
    target = Path(task.output_path)
    names = {target.name, *(Path(p).name for p in task.output_choices)}
    for name in _names(command):
        if name.name in names and _canonical(root, Path(cwd) / name) != task.output_path:
            raise DraftError("校验命令指向了不同的目标路径。", "path_mismatch")
