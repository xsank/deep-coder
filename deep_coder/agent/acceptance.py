"""Decide what must be proven independently of model claims."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from deep_coder.agent.artifacts import output_evidence
from deep_coder.agent.drafts import DraftError
from deep_coder.agent.intent import operations
from deep_coder.agent.routing import _FILES, requested_rename
from deep_coder.agent.task import Plan, Task, TaskStatus
from deep_coder.repo_map import RepositoryContext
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
    text = operations(text)
    for clause in re.split(r"[\n，,。；;]|然后|并且|并(?=修|改|更|实|保)|\band then\b", text):
        if _EDIT.search(clause) and not (_EXPLAIN.search(clause) or _ADVICE.search(clause)):
            return True
    return False


@dataclass(frozen=True)
class ChangeCheck:
    paths: list[str]
    error: str = ""
    # Only a proven lack of target edits warrants a correction. A conflict or
    # partial progress on a multi-file request must not trigger the same policy.
    edit_gap: str = ""
    files: tuple[FileSnapshot, ...] = field(default=(), repr=False)
    issue: str = ""
    import_evidence: str = ""
    artifact_evidence: str = ""

    def correction(self, request: str) -> str:
        edits, _, protected = _file_scope(request)
        targets = ", ".join(sorted(map(str, edits - protected)))[:240]
        target_hint = f"原请求涉及 {targets}。" if targets else ""
        if protected:
            target_hint += "保持不变的文件有 " + ", ".join(sorted(map(str, protected)))[:240] + "。"
        return (
            f"上轮{self.edit_gap}。{target_hint}"
            "仅在本子任务获准修改时，先核对目标文件的当前内容，再用文件编辑工具"
            "保存所需变更并确认差异。只读子任务保持只读，无法操作时说明原因。"
        )


_TARGET_VERB = re.compile(
    r"(?:修改|改动|编辑|更新|修复|新建|创建|生成|重写|写入|保存为|删除|移除|更改|替换|"
    r"change|edit|modify|update|fix|create|generate|rewrite|delete)"
    r"\s*(?:(?:以下|文件|both|files?)\s*)?(?:[:：]\s*)?[\x60'\"]?$",
    re.I,
)
_NEGATED = re.compile(
    r"(?:不(?:用|要|需要?|必|允许|得)?|禁止|无需|勿|别|切勿|\bdo not|\bdon't|\bnever)"
    r"\s*(?:(?:再|直接)\s*)?$",
    re.I,
)
_JOIN = re.compile(r"[\x60'\"]?\s*(?:、|[，,]|和|及|与|以及|and\b)\s*[\x60'\"]?", re.I)
_REFERENCE = re.compile(
    r"(?:仅供参考|仅参考|只读|仅作(?:为)?参考|\bread[- ]only|\bfor reference only)"
    r"\s*(?:[:：]\s*)?[\x60'\"]?$",
    re.I,
)
_SOURCE = re.compile(
    r"(?:参考|根据|基于|读取|依据|根据文件|参考文件|为|给|"
    r"\b(?:from|using|for|read|reference))\s*[\x60'\"]?$",
    re.I,
)
_DERIVE = re.compile(r"生成|创建|绘制|\b(?:create|generate|draw)\b", re.I)
_PRESERVE = re.compile(
    r"[\x60'\"]?\s*(?:(?P<paren>[(（])\s*)?(?:(?P<group>均|都|全部|both\b|all\b)\s*)?"
    r"(?:(?:保持|维持)?(?:不变|原样|原状|现状)|原样保留|仅供参考|仅作(?:为)?参考|只读|"
    r"(?:不需要|不用|无需|不要|禁止|不得|不)(?:再)?(?:改动|修改|编辑|更改|更新|动)|"
    r"(?:(?:is|are|remains?|stays?|should remain)\s+)?"
    r"(?:unchanged|untouched|read[- ]only|for reference only))"
    r"(?=\s*(?:$|[，,。.;；、!！)）\n]))",
    re.I,
)


def conditional_outputs(text: str) -> tuple[Path, ...]:
    """Only an explicit overwrite-or-save-as choice, never a list of references."""
    matches = list(_FILES.finditer(text))
    paths = list(dict.fromkeys(Path(m[0]) for m in matches))
    if len(paths) != 2 or paths[0].suffix.lower() != paths[1].suffix.lower():
        return ()
    right = next(m for m in matches if Path(m[0]) == paths[1])
    between = text[matches[0].end() : right.start()][-260:]
    if not re.search(
        r"(?:若|如果|如确认|则|就|\bif\b).{0,72}?(?:覆盖|重写|\boverwrite\b)"
        r".{0,40}?(?:否则|若|如果|不然|\belse\b|\botherwise\b)"
        r".{0,40}?(?:另存为|改写为|改为|写入|保存为|新建|创建|write|save(?: as)?|create)"
        r"\s*[:：]?\s*[\x60'\"]?$",
        between,
        re.I | re.S,
    ) or re.search(
        r"(?:不|勿|禁止|别|不要|不得|无需|不能|不可)\s*(?:直接)?(?:覆盖|重写)|"
        r"(?:never|not|don't) overwrite",
        between,
        re.I,
    ):
        return ()
    return tuple(paths)


def _file_scope(
    description: str, *, infer_source: bool = True
) -> tuple[set[Path], bool, set[Path]]:
    """Separate edit lists from whole-file constraints, including postfix qualifiers."""
    all_paths, explicit, protected = set(), set(), set()
    group: list[Path] = []
    group_has_verb = False
    end = 0
    in_list = excluded = False
    for match in _FILES.finditer(description):
        path = Path(match[0])
        prefix = description[end : match.start()]
        end = match.end()
        joined = _JOIN.fullmatch(prefix)
        if not joined or "," in prefix or "，" in prefix:
            group.clear()
            group_has_verb = False
        if verb := _TARGET_VERB.search(prefix):
            group_has_verb = True
            excluded = bool(_NEGATED.search(prefix[: verb.start()]))
            in_list = not excluded
        elif not joined:
            in_list = False
            excluded = bool(
                _REFERENCE.search(prefix)
                or (
                    infer_source
                    and _SOURCE.search(prefix)
                    and _DERIVE.search(description, end)
                    and not conditional_outputs(description)
                )
            )
        group.append(path)
        if excluded:
            protected.add(path)
        elif keep := _PRESERVE.match(description, end):
            # A comma can start a new clause. Never discard the entire preceding
            # edit list on account of one file's trailing "保持不变".
            together = keep["group"] or (not group_has_verb and not keep["paren"])
            subset = group if together else [path]
            protected.update(subset)
            all_paths.difference_update(subset)
            explicit.difference_update(subset)
            group.clear()
        else:
            all_paths.add(path)
            if in_list:
                explicit.add(path)
    # A verb immediately before the fallback does not make it mandatory.
    if not protected and len(all_paths) == 2 and conditional_outputs(description):
        return all_paths, False, protected
    return explicit or all_paths, bool(explicit), protected


def _targets(description: str) -> tuple[set[Path], bool]:
    """Explicit edit lists exclude references such as 'read A to update B'."""
    targets, explicit, _ = _file_scope(description)
    return targets, explicit


_EDIT_ONLY = {"edit_file", "multi_edit_file", "write_file", "insert_text"}
_INSPECT = {"read_file", "list_files", "glob_files", "grep_files"}
_EXTRA_WORK = re.compile(
    r"运行|执行|测试|提交|部署|重试|重复|再做|再次|追加|插入|删除文件|移动文件|"
    r"\b(?:run|test|commit|deploy|repeat|again|append|insert|move|delete)\b",
    re.I,
)


REPEAT_REQUEST = re.compile(
    r"重复|多次|[二两三四五六七八九十\d]\s*次|\b(?:repeat|twice|times)\b", re.I
)


def _edit_targets(task: Task) -> set[Path]:
    """Only unambiguous editing tasks can share evidence."""
    tools = set(task.tools_needed)
    if (
        task.allowed_tools is not None
        or tools - _EDIT_ONLY - _INSPECT
        or (tools and not tools & _EDIT_ONLY)
        or _EXTRA_WORK.search(task.description)
        or _EXTRA_WORK.search(task.context)
    ):
        return set()
    targets, explicit = _targets(task.description)
    if {Path(p) for p in _FILES.findall(task.description)} != targets:
        return set()
    if not explicit and (
        not tools or task.description.strip() not in _FILES.findall(task.description)
    ):
        return set()
    if any(p.is_absolute() or ".." in p.parts for p in targets):
        return set()
    return targets


def duplicate_dependency(task: Task, parent: Task) -> bool:
    """Given verified edits, skip only an exact repetition of the sole dependency."""
    return (
        not task.resumed
        and task.depends_on == [parent.id]
        and parent.description == task.description
        and parent.tools_needed == task.tools_needed
        and parent.context == task.context
        and not parent.coverage
        and not parent.remote_requested
        and not parent.tool_errors
        and parent.used_tools <= _EDIT_ONLY | _INSPECT
    )


def merge_duplicate_edits(plan: Plan, request: str = "") -> Plan:
    """Fold identical sibling edits before presenting the already validated DAG."""
    if len(plan.tasks) < 2 or REPEAT_REQUEST.search(request):
        return plan
    aliases = {}
    seen = {}
    for task in plan.tasks:
        if not _edit_targets(task):
            continue
        key = (task.description, task.context, tuple(task.tools_needed), tuple(task.depends_on))
        first = seen.setdefault(key, task.id)
        if first != task.id:
            aliases[task.id] = first
    if not aliases:
        return plan
    kept = [t for t in plan.tasks if t.id not in aliases]
    for task in kept:
        task.depends_on = list(dict.fromkeys(aliases.get(k, k) for k in task.depends_on))
    result = Plan(plan.description, kept)
    result.merged_tasks = len(aliases)
    return result


def dependency_edits(
    root: Path, records: list[FileSnapshot], plan: Plan, task: Task, start: int | None
) -> bool:
    """Check the actual writer and current net diff, never a predecessor's prose."""
    if (
        not task.requires_change
        or not task.depends_on
        or task.retry_count
        or task.mutated
        or task.denied
        or task.remote_requested
        or start is None
    ):
        return False
    targets = _edit_targets(task)
    if not targets:
        return False
    by_id = {t.id: t for t in plan.tasks}
    ancestors = set()
    pending = list(task.depends_on)
    while pending:
        parent = by_id[pending.pop()]
        if parent.status != TaskStatus.COMPLETED:
            return False
        if parent.id not in ancestors:
            ancestors.add(parent.id)
            pending.extend(parent.depends_on)
    paths = {str(root / target) for target in targets}
    current = [s for s in records[start:] if s.file_path in paths]
    if {s.file_path for s in current} != paths:
        return False
    for snap in current:
        if not snap.checked or snap.writer_id not in ancestors:
            return False
        relative = Path(snap.file_path).relative_to(root).as_posix()
        if relative not in by_id[snap.writer_id].changed_files:
            return False
    try:
        files = SnapshotTracker.preflight([s for s in records if s.file_path in paths], root)
    except (OSError, ValueError, RuntimeError):
        return False
    if any(not f.expected or f.original_content == f.expected for f in files):
        return False
    # An explicit symbol from another part of the same file is not covered.
    detail = _FILES.sub(" ", task.description)
    names = re.findall(r"[a-zA-Z_]\w*", detail, re.ASCII)
    anchors = {n for n in names if "_" in n or re.search("[a-z][A-Z]", n)}
    anchors.update(re.findall(r"[\x60'\"]([a-zA-Z_]\w*)[\x60'\"]", detail, re.ASCII))
    if re.search(r"[\u4e00-\u9fff]", detail):
        anchors.update(n for n in names if n.lower() not in {"and", "js", "ts", "python"})
    else:
        anchors.update(
            re.findall(
                r"\b(?:function|class|method|variable|field)\s+([a-zA-Z_]\w*)", detail, re.ASCII
            )
        )
    if anchors:
        changed = set()
        for f in files:
            for line in difflib.unified_diff(
                (f.original_content or "").splitlines(), f.expected.splitlines(), n=0
            ):
                if line.startswith(("+", "-")):
                    changed.update(re.findall(r"[a-zA-Z_]\w*", line, re.ASCII))
        if not anchors <= changed:
            return False
    return True


def acknowledges_dependency(task: Task, result: str) -> bool:
    """Allow a no-write result to reach review only after independently checking its files."""
    if (
        task.mutated
        or task.write_attempts
        or task.denied
        or task.remote_requested
        or task.pending_effect
        or task.tool_errors
        or task.used_tools - _INSPECT
    ):
        return False
    return bool(
        re.search(
            r"(?:前序|上一步|依赖任务|上游|先前|之前).{0,28}(?:已|完成|更新|修改|覆盖|满足)|"
            r"已(?:在|由).{0,12}(?:上一步|前序|上游|依赖任务)|无需(?:再次|重复)修改|"
            r"\balready\s+(?:done|updated|covered|implemented|completed|fixed|changed|applied)\b",
            result,
            re.I,
        )
        and not re.search(
            r"未完成|未满足|尚未|无法|失败|未实现|未覆盖|未更新|未修改|需要补做|"
            r"\b(?:failed|unable|not yet|incomplete)\b",
            result,
            re.I,
        )
    )


def validate_changes(
    root: Path,
    records: list[FileSnapshot],
    request: str,
    required: bool,
    plan: Plan,
    previous: tuple[Plan, ...] = (),
    repo: RepositoryContext | None = None,
) -> ChangeCheck:
    """Use this request's first pre-images and actual current files, across rounds."""
    try:
        changes = SnapshotTracker.preflight(records, root)
    except (OSError, ValueError, RuntimeError) as exc:
        return ChangeCheck([], str(exc), issue="snapshot_conflict")
    files = tuple(s for s in changes if s.original_content != s.expected)
    paths = sorted(Path(s.file_path).relative_to(root).as_posix() for s in files)
    required |= bool(records)
    if required and not paths:
        return ChangeCheck(
            [],
            "未检测到本次任务的实际文件修改，请用文件工具保存变更。",
            "没有文件净变化" if records else "没有成功的文件写入",
            issue="no_net_change" if records else "no_write",
        )
    if required:
        matched_request = False
        modified = {root / name for name in paths}
        tasks = [t for p in (*previous, plan) for t in p.tasks if t.requires_change]
        for task in [None, *tasks]:
            # "Read foo.py, fix the function that creates X" is an edit. Only
            # infer references from creation verbs for actual generation nodes.
            # Explicit read-only clauses and user constraints always apply.
            targets, explicit_list, protected = _file_scope(
                task.description if task else request,
                infer_source=task is None or bool(task.output_path),
            )
            if task and task.output_choices:
                selected = {root / p for p in task.output_choices} & modified
                if selected != {root / task.output_path}:
                    return ChangeCheck(
                        paths,
                        "条件生成任务必须且只能修改选定文件。",
                        files=files,
                        issue="wrong_target",
                    )
                targets, explicit_list = {Path(task.output_path)}, True
            # User constraints apply to the whole request. A worker's read-only
            # reference may be another worker's independently approved edit.
            if protected:
                affected = modified
                if task:
                    affected = modified.intersection(root / name for name in task.changed_files)
                violations = sorted(str(t) for t in protected if root / t in affected)
                if violations:
                    return ChangeCheck(
                        paths,
                        f"要求保持不变的文件被修改了。请核对 {', '.join(violations)}。",
                        files=files,
                        issue="protected_target",
                    )
            if not targets:
                continue
            hits = {t for t in targets if root / t in modified}
            if task is None and hits:
                matched_request = True
            if not hits or (explicit_list and hits != targets):
                missing = ", ".join(sorted(str(t) for t in targets - hits))
                return ChangeCheck(
                    paths,
                    f"未检测到目标文件 {missing} 的实际修改。",
                    "" if matched_request or hits else "修改未命中目标文件",
                    files,
                    "missing_target" if hits else "wrong_target",
                )
    for t in plan.tasks:
        if t.coverage and not dependency_edits(
            root, records, plan, t, previous[-1].snapshot_end if previous else 0
        ):
            return ChangeCheck(
                paths, "前序修改证据失效，请核对当前文件。", files=files, issue="stale_dependency"
            )
    result = ChangeCheck(paths, files=files)
    try:
        proof = output_evidence(
            plan,
            previous,
            {Path(s.file_path).relative_to(root).as_posix(): s.expected for s in files},
            request,
        )
    except DraftError as exc:
        return replace(result, error=str(exc), issue=exc.code)
    result = replace(result, artifact_evidence=proof)
    if repo and files:
        conflict, evidence = repo.check_imports(files)
        scoped = next((t.edit_paths for t in plan.tasks if t.edit_paths), ())
        if not conflict and scoped and (rename := requested_rename(request)):
            conflict = repo.check_rename(files, scoped, *rename)
        if conflict:
            return replace(result, error=conflict, issue="inconsistent_files")
        return replace(result, import_evidence=evidence)
    return result


def round_progress(previous: Plan | None, records: list[FileSnapshot], check: bool | None) -> str:
    """Compare actual content at two approved boundaries, including write-then-revert."""
    start = previous.snapshot_end if previous else 0
    if start is None or not 0 <= start <= len(records):
        return "unknown"
    before: dict[str, str | None] = {}
    after: dict[str, str | None] = {}
    for snap in records[start:]:
        before.setdefault(snap.file_path, snap.original_content)
        after[snap.file_path] = snap.expected
    if before != after:
        return "changed"
    if check and (not previous or not previous.check_passed):
        return "check_passed"
    return "unchanged"


def new_action(current: Plan, proposed: Plan, available: set[str] | None = None) -> bool:
    """Allow a concrete fix after inspection, not another pass over the same work."""

    def actions(plan: Plan, visible: set[str] | None = None) -> set[str]:
        result = set()
        for t in plan.tasks:
            tools = set(t.tools_needed)
            if not tools and edit_requested(t.description):
                tools.update(FILE_TOOLS)
            if visible is not None:
                tools.intersection_update(visible)
            if t.allowed_tools is not None:
                tools.intersection_update(t.allowed_tools)
            if FILE_TOOLS.intersection(tools):
                result.add("edit")
            if "exec_shell" in tools:
                result.add("check")
        return result

    attempted = actions(current)
    if any(t.write_attempts for t in current.tasks):
        attempted.add("edit")
    if any("exec_shell" in t.used_tools for t in current.tasks):
        attempted.add("check")
    return bool(actions(proposed, available) - attempted)


# Reviewer labels describe a claimed gap only. They cannot change the decision,
# grant tools, or override independent validation.
REVIEW_CODES = ("missing_change", "incorrect_change", "evidence", "tests", "other")
REVIEW_ISSUES = {
    "empty_response": "复核模型返回了空内容。",
    "invalid_json": "复核结果无法解析为单个 JSON 对象。",
    "invalid_schema": "复核结果缺少有效报告或补做计划。",
}


@dataclass
class FollowUp:
    round: int
    reason_code: str
    runtime_issue: str
    progress: str
    task_count: int
    reason: str = field(repr=False)
    decision: str = "blocked"

    def public(self) -> dict[str, int | str]:
        """Export counters and fixed labels only, including on checkpoint restore."""
        return {
            "round": self.round,
            "reason_code": self.reason_code,
            "runtime_issue": self.runtime_issue,
            "progress": self.progress,
            "task_count": self.task_count,
            "decision": self.decision,
        }

    def __post_init__(self) -> None:
        if (
            type(self.round) is not int
            or self.round < 1
            or type(self.task_count) is not int
            or not 0 <= self.task_count <= 64
            or not isinstance(self.reason, str)
            or self.reason_code not in REVIEW_CODES
            or self.runtime_issue
            not in (
                "none",
                "no_write",
                "no_net_change",
                "wrong_target",
                "file_check",
                "tool_error",
                "task_failed",
                "check_failed",
            )
            or self.progress not in ("unknown", "changed", "check_passed", "unchanged")
            or self.decision
            not in (
                "blocked",
                "invalid_plan",
                "round_limit",
                "no_progress",
                "rejected",
                "scheduled",
            )
        ):
            raise ValueError("补做记录无效")


def runtime_issue(plan: Plan, changes: ChangeCheck) -> str:
    if plan.check_passed is False:
        return "check_failed"
    if any(t.tool_errors for t in plan.tasks):
        return "tool_error"
    if changes.error:
        return {
            "没有成功的文件写入": "no_write",
            "没有文件净变化": "no_net_change",
            "修改未命中目标文件": "wrong_target",
        }.get(changes.edit_gap, "file_check")
    return "task_failed" if plan.failed_tasks else "none"


def failure_code(plan: Plan, changes: ChangeCheck) -> str | None:
    """Preserve the concrete blocker even when the model returned a valid report."""
    issue = runtime_issue(plan, changes)
    if issue == "tool_error" and any(
        t.failure_code == "repeated_tool_error" for t in plan.failed_tasks
    ):
        return "repeated_tool_error"
    if issue == "none":
        return None
    if issue in ("file_check", "wrong_target") and changes.issue:
        return changes.issue
    if issue == "task_failed":
        return next(
            (t.failure_code for t in plan.failed_tasks if t.failure_code not in (None, "blocked")),
            "task_failed",
        )
    return issue
