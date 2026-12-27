"""Local, deterministic routing. A route never grants permission to run a tool."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from deep_coder.agent.task import Plan, Task
from deep_coder.config import Config, RoutingMode, parse_mode
from deep_coder.models import ModelRole

FLASH, PRO = ModelRole.FLASH, ModelRole.PRO

# Prefer the regular planner for ambiguous requests. Shortcuts require affirmative
# evidence of a narrow task and are constrained again when tools are dispatched.
_RISK = re.compile(
    r"权限|鉴权|授权|认证|登录|密钥|密码|令牌|支付|账务|安全|生产环境|迁移|部署|删除|回滚|数据丢失|"
    r"api[ _-]?key|access[ _-]?token|private[ _-]?key|sign[ _-]?in|"
    r"auth(?:entication|orization)?(?![a-z])|login|password|permission|credential|secret|security|"
    r"payment|billing|migration|deploy|production|rollback|delete|drop table|git (?:push|reset)|"
    r"(?:^|[/\s])(?:\.github/|\.env\b|dockerfile\b|\.gitlab-ci)|\b(?:sudo|chmod|rm|acl|oauth|jwt)\b",
    re.I,
)
_COMPLEX = re.compile(
    r"架构|重构|多模块|跨模块|全项目|整个项目|全仓|审查|审计|并发|竞态|死锁|分布式|性能优化|"
    r"架构设计|重试失败|多次失败|又失败|仍然失败|"
    r"architectur|refactor|monorepo|(?<![a-z])review|audit|cross.module|concurren|race condition|"
    r"deadlock|distributed|performance optim|failed again|still failing",
    re.I,
)
_FILES = re.compile(
    r"(?<![\w./-])(?:\.?/)?(?:[\w.-]+/)*[\w-][\w.-]*\.(?:pyi?|[jt]sx?|mjs|cjs|vue|svelte|"
    r"java|kt|go|rs|rb|php|swift|cs|c|cc|cpp|hpp|h|sh|sql|json|toml|ini|ya?ml|css|html|md|txt)"
    r"(?![a-z0-9_/-])",
    re.I | re.ASCII,
)
_MULTI = re.compile(
    r"分步|接着|再检查|再运行|并运行|并修改|并更新|以及|跨文件|多个文件|所有文件|多文件|各个文件|"
    r"重命名|并且|然后|同时|执行命令|运行测试|补充测试|"
    r"添加测试|提交|rename|multi.file|across files|"
    r"and (?:run|test|commit|update)|run (?:the )?tests?",
    re.I,
)
_EDIT = re.compile(
    r"改为|改成|改到|替换为|替换成|设为|设置为|调整为|更正为|"
    r"\b(?:change|replace|update|set|switch)\b.+?\b(?:to|with)\s+\S",
    re.I,
)
_WRITE = re.compile(
    r"修改|编辑|写入|写一个|改一下|改下|改动|改进|修正|完善|调整|优化|扩展|迁移|构建|编译|测试|"
    r"修复|新增|添加|替换|增加|更改|生成|更新|创建|实现|运行|执行|"
    r"\b(?:fix|write|edit|add|create|modify|implement|update|replace|run|test(?![./])|change|build)\b",
    re.I,
)
_READ = re.compile(
    r"阅读|查看|解释|解读|展示|查找|定位|列出|显示|读取|搜索代码|"
    r"\b(?:read|explain|show|find|locate|list)\b",
    re.I,
)
_ADVICE = re.compile(
    r"如何|怎么|是否|建议|方案|不要|不改|别改|只读|[?？]|"
    r"\b(?:how|why|should|could|without|do not|don't|explain|read.only)\b",
    re.I,
)
_LOCATE = re.compile(r"目录|查找|定位|\b(?:find|locate|list)\b", re.I)
_LOCAL_READ = frozenset({"read_file", "list_files", "grep_files", "glob_files"})
_LOCAL_EDIT = frozenset({"read_file", "edit_file", "multi_edit_file"})
_SENSITIVE_TOOLS = {"git_commit", "git_checkout", "git_branch", "delete_file", "move_file"}


@dataclass(frozen=True)
class Route:
    mode: RoutingMode | Literal["fixed"]
    planner: ModelRole
    executor: ModelRole
    reviewer: ModelRole
    reason: str
    shortcut: Literal["read", "edit", "ocr", "search", ""] = ""
    target: str = ""

    def local_plan(self, request: str) -> Plan | None:
        if not self.shortcut:
            return None
        task = Task("direct", request)
        self.apply_scope(task)
        return Plan(self.reason, [task])

    def apply_scope(self, task: Task) -> None:
        task.allowed_tools = {
            "read": frozenset({"read_file"}) if self.target else _LOCAL_READ,
            "edit": _LOCAL_EDIT,
            "ocr": frozenset({"ocr"}),
            "search": frozenset({"web_search"}),
        }[self.shortcut]
        task.file_target = self.target
        task.requires_change = self.shortcut == "edit"

    def retry_role(self) -> ModelRole:
        # A transient tool or network failure is not evidence of model incapacity.
        return self.executor


def requires_pro(text: str) -> bool:
    return len(text) > 1200 or bool(_RISK.search(text) or _COMPLEX.search(text))


def needs_pro_review(plan: Plan) -> bool:
    return (
        len(plan.tasks) >= 5
        or _RISK.search(plan.description) is not None
        or any(
            _RISK.search(t.description)
            or _SENSITIVE_TOOLS.intersection(t.used_tools)
            or _SENSITIVE_TOOLS.intersection(t.tools_needed)
            or any(e.startswith("exec_shell ") and _RISK.search(e) for e in t.evidence)
            or any(_RISK.search(path) for path in t.changed_files)
            for t in plan.tasks
        )
    )


def choose_route(request: str, mode: RoutingMode) -> Route:
    text = request.strip()
    if mode == "quality":
        return Route(mode, PRO, PRO, PRO, "质量优先")
    high_risk = requires_pro(text)
    if mode == "auto" and high_risk:
        return Route(mode, PRO, FLASH, PRO, "复杂任务或敏感操作")
    files = set(_FILES.findall(text)) if len(text) <= 240 else set()
    if (
        len(text) <= 240
        and len(files) <= 1
        and not _MULTI.search(text)
        and not high_risk
        and "\n" not in text
    ):
        target = next(iter(files), "")
        if target.startswith(("/", "..")) or ".." in target.split("/"):
            target = ""
        if target and _EDIT.search(text) and not _ADVICE.search(text):
            return Route(mode, FLASH, FLASH, FLASH, "单文件定向修改", "edit", target)
        if not _WRITE.search(text) and not _EDIT.search(text):
            if re.search(r"(?:^ocr\s|用\s*ocr|ocr\s*识别|识别(?:截图|图片|扫描件))", text, re.I):
                return Route(mode, FLASH, FLASH, FLASH, "识别文档原文", "ocr")
            if re.search(r"联网搜索|网上查找|^web search |search (?:the )?web for ", text, re.I):
                return Route(mode, FLASH, FLASH, FLASH, "检索公开资料", "search")
            if _READ.search(text):
                if _LOCATE.search(text):
                    return Route(mode, FLASH, FLASH, FLASH, "只读查询", "read")
                if target:
                    return Route(mode, FLASH, FLASH, FLASH, "只读查询", "read", target)
    if mode == "economy":
        return Route(mode, FLASH, FLASH, FLASH, "节省费用")
    return Route(mode, FLASH, FLASH, FLASH, "常规任务")


def skill_role(config: Config, command: str, prompt: str) -> ModelRole:
    mode = config.agent.routing_mode
    if mode == "economy":
        return FLASH
    if mode == "quality" or command in ("/review", "/think") or requires_pro(prompt):
        return PRO
    return FLASH


def mode_command(config: Config, value: str) -> str:
    if value.strip():
        config.agent.routing_mode = parse_mode(value)
    return (
        f"当前模式 {config.agent.routing_mode} · "
        "auto 自动选择 / economy 仅 Flash / quality 编程任务优先 Pro"
    )
