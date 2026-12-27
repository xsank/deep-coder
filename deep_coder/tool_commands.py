"""Direct external commands shared by the terminal and IDE, without a planning call."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from deep_coder.config import Config
from deep_coder.tools.base import DeepSeekTool, ToolRegistry, ToolResult

REMOTE_COMMANDS = {
    "/search": ("web_search", "搜索公开网页"),
    "/images": ("web_search", "以文搜图或通过公开图片网址搜图"),
    "/fetch": ("web_fetch", "获取公开网页正文"),
    "/ocr": ("ocr", "识别截图或文档原文"),
    "/parse": ("parse_document", "针对文档提问"),
}


def approval_details(config: Config, name: str, arguments: str) -> str:
    notices = {
        "web_search": "发送搜索词或公开图片地址，有结果时每次 ¥0.005",
        "web_fetch": "发送网页地址，返回正文时每次 ¥0.005",
        "ocr": "上传完整文件进行 OCR，每页 ¥0.0015",
        "parse_document": "上传完整文件并由 Flash 回答。按页解析 ¥0.0015/页，另计模型费用。"
        "用后请求删除，申请一小时过期",
    }
    if name not in notices:
        return arguments
    data = json.loads(arguments)
    notice = notices[name]
    if name == "parse_document" and isinstance(data, dict):
        from deep_coder.tools.documents import is_user_data

        if is_user_data(str(data.get("file_path", ""))):
            notice = "上传完整文件，按 Flash 问答用量计费。用后请求删除，申请一小时过期"
    return json.dumps(
        {
            "接收服务": urlsplit(config.model.base_url).hostname,
            "操作": notice,
            "参数": data,
        },
        ensure_ascii=False,
    )


def _arguments(cmd: str, text: str) -> dict[str, Any]:
    if not text:
        raise ValueError(f"请在 {cmd} 后输入查询、网址或文件路径。")
    if cmd == "/fetch":
        return {"url": text}
    if cmd == "/search":
        return {"query": text}
    if cmd == "/images":
        if text.startswith(("https://", "http://")):
            return {"search_type": "image_to_image", "image_url": text}
        return {"search_type": "text_to_image", "query": text}
    rich = text.startswith("--layout ")
    if rich:
        text = text.removeprefix("--layout ").strip()
    file, _, question = text.partition(" -- ") if cmd == "/parse" else (text, "", "")
    args = {"file_path": file.strip().strip('"')}
    if rich:
        args["purpose"] = "rich_layout_recognition"
    if question.strip():
        args["question"] = question.strip()
    return args


async def run_remote_command(
    registry: ToolRegistry,
    cmd: str,
    text: str,
    approve: Callable[[str, str], Awaitable[bool]],
) -> ToolResult:
    name = REMOTE_COMMANDS[cmd][0]
    tool = registry.get(name)
    if not isinstance(tool, DeepSeekTool):
        return ToolResult.error(f"找不到工具 {name}")
    if not registry.enabled(name):
        flag = "--web" if tool.permission == "web_allowed" else "--documents"
        return ToolResult.error(
            f"工具已关闭。启动时加 {flag} 或在用户配置顶层设置 {tool.permission} = true。"
        )
    if not registry.config.has_api_key:
        return ToolResult.error("请先设置 DEEPSEEK_API_KEY。")
    try:
        args = json.dumps(_arguments(cmd, text.strip()), ensure_ascii=False)
        if registry.config.approval_policy != "auto":
            if not await approve(name, approval_details(registry.config, name, args)):
                return ToolResult.error("已拒绝，未发送请求。")
        return await registry.dispatch(name, args)
    except ValueError as exc:
        return ToolResult.error(str(exc))
