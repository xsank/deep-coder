"""DeepSeek Search and Fetch. Remote resources are never fetched locally."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from urllib.parse import urlsplit

import httpx

from deep_coder.client import WEB_REQUEST_CNY, UsageStats
from deep_coder.config import ModelConfig
from deep_coder.tools.base import DeepSeekTool, ToolResult
from deep_coder.tools.remote import credentials, failure, response_data


def public_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or len(url) > 8192
    ):
        raise ValueError("Unsupported URL")
    return url


async def request(
    model: ModelConfig | None, usage: UsageStats | None, route: str, **payload: Any
) -> dict:
    base, headers = credentials(model)
    with usage.hold(WEB_REQUEST_CNY) if usage else nullcontext():
        async with httpx.AsyncClient(timeout=35, follow_redirects=False) as client:
            response = await client.post(f"{base}/v1/tools/{route}", headers=headers, json=payload)
    return response_data(response)


def _entry(item: dict, need_content: bool) -> str:
    lines = [f"{item['title']} ({item['url']})"]
    image = item.get("image") or {}
    link = image.get("originurl") or image.get("url") or image.get("thumbnail_url")
    if link:
        lines.append(f"图片 {image.get('image_alt') or ''} {link}")
    content = item.get("content") if need_content else ""
    if isinstance(content, list):
        content = "\n".join(
            part.get("text", "")
            if part.get("type") == "text"
            else f"{part.get('img_alt') or ''} {part.get('img_url') or ''}"
            for part in content
        )
    lines.append(content or item.get("summary") or item.get("snippet") or "")
    return "\n".join(lines)


class WebSearchTool(DeepSeekTool):
    name = "web_search"
    description = (
        "Search public documentation or images with DeepSeek. query accepts site:, lang:, "
        "after:, before: filters. Cite source URLs. Never include private code or credentials."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "maxLength": 10000,
                "description": "Required except for image_to_image.",
            },
            "search_type": {"type": "string", "enum": ["text", "text_to_image", "image_to_image"]},
            "image_url": {
                "type": "string",
                "description": "Public image URL for image_to_image only.",
            },
            "need_content": {"type": "boolean", "description": "Include available page text."},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        "required": [],
    }

    async def execute(
        self,
        query: str = "",
        max_results: int = 5,
        *,
        search_type: str = "text",
        image_url: str | None = None,
        need_content: bool = False,
        model: ModelConfig | None = None,
        usage: UsageStats | None = None,
    ) -> ToolResult:
        try:
            if search_type not in ("text", "text_to_image", "image_to_image"):
                raise ValueError("不支持的搜索类型")
            if not isinstance(query, str) or len(query) > 10000:
                raise ValueError("搜索词最多 10000 字符")
            if not query.strip() and search_type != "image_to_image":
                raise ValueError("Empty search query.")
            if type(max_results) is not int or not isinstance(need_content, bool):
                raise ValueError("搜索数量或正文选项无效")
            count = max(1, min(50, max_results))
            payload: dict[str, Any] = {"count": count}
            if query.strip():
                payload["query"] = query
            if need_content:
                payload["need_content"] = True
            if search_type != "text":
                payload["type"] = search_type
            if search_type == "image_to_image":
                payload["image"] = {"url": public_url(image_url or "")}
            elif image_url is not None:
                raise ValueError("只有以图搜图可传入图片地址")
            data = await request(model, usage, "search", **payload)
            results = data["results"]
            if not isinstance(results, list):
                raise ValueError("搜索结果格式异常")
            if results and usage:
                usage.web_requests += 1
            entries = [_entry(item, need_content) for item in results[:count]]
            text = "\n\n".join(entries) or "No results"
            if len(text) > 50000:
                text = text[:50000] + "\n… 搜索结果已截断"
            return ToolResult.ok(text, result_count=len(entries))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return ToolResult.error(f"DeepSeek 搜索失败，{failure(exc)}")


class WebFetchTool(DeepSeekTool):
    name = "web_fetch"
    description = "Get public web page text through DeepSeek. Do not send private URLs."
    parameters = {
        "type": "object",
        "properties": {"url": {"type": "string"}, "max_chars": {"type": "integer"}},
        "required": ["url"],
    }

    async def execute(
        self,
        url: str,
        max_chars: int = 50000,
        *,
        model: ModelConfig | None = None,
        usage: UsageStats | None = None,
    ) -> ToolResult:
        if not url.strip():
            return ToolResult.error("Empty URL.")
        try:
            if not urlsplit(url).scheme:
                url = "https://" + url
            data = await request(model, usage, "fetch", url=public_url(url))
            text = data["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("抓取结果没有正文")
            if usage:
                usage.web_requests += 1
            limit = max(1, min(50000, max_chars))
            if len(text) > limit:
                text = text[:limit] + "\n... (truncated)"
            return ToolResult.ok(
                f"Source: {url}\n\n{text}", domain=urlsplit(url).netloc, chars=len(text)
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            return ToolResult.error(f"DeepSeek 网页抓取失败，{failure(exc)}")
