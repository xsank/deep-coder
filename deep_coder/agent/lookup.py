"""Single, explicit workspace metadata questions. Never execute model-supplied paths."""

from __future__ import annotations

import re
from pathlib import Path

from deep_coder.agent.intent import asks_location
from deep_coder.agent.task import Plan
from deep_coder.tools.workspace import workspace_path

# Require the entire request to be accounted for. Unknown words, extra targets
# and compound actions go through ordinary planning.
_NAME = re.compile(
    r"(?<![\w./-])(?:\.?/)?(?:[\w.-]+/)*[\w.-]+\.[A-Za-z0-9]{1,16}(?![\w./-])", re.ASCII
)
_WORDS = re.compile(
    r"请问|请|帮我|告诉我|查一下|查询|查看|确认|找一下|刚刚|刚才|上次|之前|这个|那个|"
    r"文件夹|文件|目录|路径|位置|绝对|相对|完整|大小|字节|最后|最新|多大|多少|"
    r"存放|保存|生成|输出|写入|创建|更新时间|修改时间|时间|存在|是否|"
    r"在哪里|哪儿|哪里|哪个|什么|何处|放|在|存|到|了|的|是|吗|呢|和|及|与|"
    r"\b(?:where|is|was|the|file|saved|stored|located|path|of|size|what|last|modified|"
    r"update|time|absolute|full|find|show|me|and|please|how|large|big)\b|[\s\x60'\"?？。，,！!]+",
    re.I,
)


def lookup_name(request: str, previous: str = "") -> str:
    if len(request) > 240 or not asks_location(request):
        return ""
    matches = list(_NAME.finditer(request))
    if len(matches) == 1:
        match = matches[0]
        name = match[0]
        if re.search(
            r"(?:生成|创建|写入|保存|输出)(?:文件|到|为)?\s*[\x60'\"]?$", request[: match.start()]
        ):
            return ""
        rest = request[: match.start()] + " " + request[match.end() :]
    elif not matches and previous and re.search(r"刚刚|刚才|上次|之前", request):
        name, rest = previous, request
    else:
        return ""
    return "" if _WORDS.sub("", rest) else name


def grounded_location(root: Path, request: str, answer: str, plans: list[Plan]) -> bool:
    """For planned file lookups, reject paths unsupported by native tool output."""
    names = _NAME.findall(request)
    if not asks_location(request) or len(names) != 1:
        return True
    name = Path(names[0])
    matches = set()
    no_match = False
    for plan in plans:
        for task in plan.tasks:
            for obs in task.observations:
                base = root / obs.subject
                if obs.tool == "read_file":
                    candidates = [base]
                elif obs.tool in ("glob_files", "list_files"):
                    no_match |= obs.excerpt in ("(no matches)", "(empty)")
                    candidates = [
                        base / line.removeprefix("f ") for line in obs.excerpt.splitlines()
                    ]
                else:
                    continue
                for candidate in candidates:
                    if candidate.name != name.name or not candidate.is_relative_to(root):
                        continue
                    if len(name.parts) > 1 and root / name != candidate:
                        continue
                    try:
                        if (
                            workspace_path(root, str(candidate)) == candidate
                            and candidate.is_file()
                        ):
                            matches.add(candidate)
                    except (OSError, ValueError, RuntimeError):
                        continue
    if not matches:
        return no_match and bool(
            re.search(r"未找到|没有找到|未发现|无匹配|not found|no matches", answer, re.I)
        )
    claims = [root / item for item in _NAME.findall(answer) if Path(item).name == name.name]
    return bool(claims) and all(item in matches for item in claims)
