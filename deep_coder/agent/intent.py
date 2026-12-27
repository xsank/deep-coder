"""Read the user's constraints independently of planner prose and tool suggestions."""

from __future__ import annotations

import re

# Keep the objects (including sensitive paths) and affirmative clauses intact.
_PROHIBITED = re.compile(
    r"(?:不要|不用|不必|不准|不允许|不需要|不得|不能|无需|禁止|切勿|勿|别|不)\s*"
    r"(?:(?:再|直接|实际|随意|做任何)\s*)?"
    r"(?:修改|改动|改写|改|移动|删除|移除|写入|写|保存|生成|创建|提交|编辑|更改|执行|运行|重命名)"
    r"(?:\s*(?:、|或|和|及|与)\s*(?:修改|移动|删除|移除|写入|保存|生成|创建|提交|编辑|更改))*"
    r"|\b(?:do not|don't|never|without)\s+"
    r"(?:edit|editing|modify|modifying|change|changing|write|writing|save|saving|move|moving|"
    r"delete|deleting|remove|removing|create|generate|commit|run)"
    r"(?:\s*(?:,|or|and)\s*(?:edit|modify|change|write|save|move|delete|remove|commit))*\b",
    re.I,
)
_DESCRIPTIVE = re.compile(
    r"(?:修改|更新|创建|生成)(?:时间|日期|记录|历史)|实现(?:位置|方式|细节|原理|逻辑)|"
    r"\b(?:last\s+)?(?:update|change|creation|modification) (?:time|date|history)\b",
    re.I,
)
_LOCATION = re.compile(
    r"(?:保存|生成|写入|创建|输出|存放|放|存在|存|放置)?(?:到|在)?"
    r"(?:哪(?:儿|里|个(?:文件夹|目录|路径|位置))|何处|什么(?:目录|路径|位置))"
    r"|(?:保存|存放|文件|绝对|相对|完整)(?:的)?(?:路径|位置)|多大|文件大小|"
    r"(?:修改|生成|更新|创建)时间|多少字节|是否存在|"
    r"\b(?:size of|how (?:large|big) is)\b|"
    r"\b(?:where (?:is|was|did)|file size|last (?:update|modified)|absolute path)\b",
    re.I,
)
_INSPECT = re.compile(
    r"只读|查看|读取|解释|说明|分析|建议|如何|怎么|为什么|指明|检查是否|查询|"
    r"在哪|位于|是什么|谁调用|调用方有哪些|列出|定位|找出|查找|告诉我|"
    r"\b(?:read.only|show|explain|locate|find|list|why|where|how|review|inspect|analy[sz]e)\b",
    re.I,
)
_CHECK = re.compile(
    r"(?:运行|执行|跑)(?:一下|一遍|次|全部|单元|所有|全量)?\s*(?:测试|单测|用例|检查|pytest|构建|编译)"
    r"|(?:运行|执行|跑)\s*(?:单元|集成|回归)?测试|"
    r"\b(?:run|execute)\s+(?:the\s+)?(?:unit\s+)?(?:tests?|checks?|pytest|build)\b",
    re.I,
)


def operations(text: str) -> str:
    return _DESCRIPTIVE.sub("", _PROHIBITED.sub(" ", text))


def asks_location(text: str) -> bool:
    return bool(_LOCATION.search(text))


def inspection(text: str) -> bool:
    return bool(_INSPECT.search(text) or _PROHIBITED.search(text) or asks_location(text))


def wants_check(text: str) -> bool:
    return bool(
        _CHECK.search(operations(text))
        and not re.search(r"如何|怎么|为什么|\b(?:how|why)\b", text, re.I)
    )
