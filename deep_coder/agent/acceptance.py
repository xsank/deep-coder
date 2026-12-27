"""Decide what must be proven independently of model claims."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from deep_coder.agent.routing import _FILES
from deep_coder.agent.task import Plan
from deep_coder.tools.base import FileSnapshot, SnapshotTracker

FILE_TOOLS = {
    "write_file",
    "edit_file",
    "multi_edit_file",
    "insert_text",
    "delete_file",
    "move_file",
}
_EDIT = re.compile(
    r"修复|修正|修好|解决|改为|改成|改到|修改|改下|改一下|更改|编辑|写入|写一个|保存文件|调整为|改一改|生成文件|"
    r"实现|重构|重命名|替换|新增|新建|创建|添加|增加|更新|删除|移除|完善|改进|优化|补充测试|"
    r"\b(?:fix|correct|patch|repair|edit|modify|write|implement|refactor|rename|replace|create|add|"
    r"update|change|remove|delete|optimize|save|rewrite)\b",
    re.I,
)
_ADVICE = re.compile(
    r"不(?:用|要|需|必|允许)?(?:做任何|直接|实际)?(?:改|修|编|写|保存)|只读|"
    r"\b(?:without (?:editing|changing|modifying)|do not (?:edit|modify|change)|read.only)\b",
    re.I,
)
_EXPLAIN = re.compile(
    r"如何|怎么|建议|解释|分析|思路|方案|审查|检查是否|查看|理解|了解|读取|阅读|介绍|原理|"
    r"检查(?:已|本次)?修改|验证(?:已|本次)?修(?:复|改)|确认(?:已|本次)?修(?:改|复)|"
    r"\b(?:how (?:do|to|can|would)|explain|review|describe|analy[sz]e|suggest|why)\b",
    re.I,
)


def claims_edit(text: str) -> bool:
    """Catch an edit claim even when the user referred implicitly to prior work."""
    return bool(
        re.search(
            r"(?:^|[\s，。！])(?:我|我们)?已(?:经|成功|完成)?(?:修复|修改|编辑|更新|写入|删除|保存|新增|创建)|"
            r"\b(?:I|we)(?:'ve| have)? (?:fixed|modified|edited|updated|created|saved|deleted)\b",
            text,
            re.I,
        )
    )


def edit_requested(text: str) -> bool:
    for clause in re.split(r"[\n，,。；;]|然后|并且|并(?=修|改|更|实|保)|\band then\b", text):
        if _EDIT.search(clause) and not (_EXPLAIN.search(clause) or _ADVICE.search(clause)):
            return True
    return False


def scope_plan(plan: Plan) -> bool:
    needed = (
        edit_requested(plan.description) if not any(t.allowed_tools for t in plan.tasks) else False
    )
    for task in plan.tasks:
        if task.allowed_tools is None:
            task.requires_change = bool(FILE_TOOLS.intersection(task.tools_needed)) or (
                edit_requested(task.description)
            )
        needed |= task.requires_change
    return needed


@dataclass(frozen=True)
class ChangeCheck:
    paths: list[str]
    error: str = ""
    # Only a proven lack of target edits warrants a correction. A conflict or
    # partial progress on a multi-file request must not trigger the same policy.
    edit_gap: str = ""

    def correction(self, request: str) -> str:
        targets = ", ".join(dict.fromkeys(_FILES.findall(request)))[:240]
        target_hint = f"原请求涉及 {targets}。" if targets else ""
        return (
            f"上轮{self.edit_gap}。{target_hint}"
            "仅在本子任务获准修改时，先核对目标文件的当前内容，再用文件编辑工具"
            "保存所需变更并确认差异。只读子任务保持只读，无法操作时说明原因。"
        )


def validate_changes(
    root: Path, records: list[FileSnapshot], request: str, required: bool, plan: Plan
) -> ChangeCheck:
    """Use this request's first pre-images and actual current files, across rounds."""
    try:
        changes = SnapshotTracker.preflight(records, root)
    except (OSError, ValueError, RuntimeError) as exc:
        return ChangeCheck([], str(exc))
    paths = sorted(
        Path(s.file_path).relative_to(root).as_posix()
        for s in changes
        if s.original_content != s.expected
    )
    required |= bool(records)
    if required and not paths:
        return ChangeCheck(
            [],
            "未检测到本次任务的实际文件修改，请用文件工具保存变更。",
            "没有文件净变化" if records else "没有成功的文件写入",
        )
    if required:
        matched_request = False
        for description in [request] + [t.description for t in plan.tasks if t.requires_change]:
            targets = {Path(p) for p in _FILES.findall(description)}
            if not targets:
                continue
            hits = {t for t in targets if any((root / path) == (root / t) for path in paths)}
            if description == request and hits:
                matched_request = True
            explicit_list = re.search(
                r"(?:修改|编辑|更新|修复|change|edit|update|fix)\s*(?:以下|both\s+)?"
                r"[\w./-]+\.\w+\s*(?:、|和|与|,|and\b)",
                description,
                re.I,
            )
            if not hits or (explicit_list and hits != targets):
                missing = ", ".join(sorted(str(t) for t in targets - hits))
                return ChangeCheck(
                    paths,
                    f"未检测到目标文件 {missing} 的实际修改。",
                    "" if matched_request or hits else "修改未命中目标文件",
                )
    return ChangeCheck(paths)
