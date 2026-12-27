"""Only the configured DeepSeek API is used for optional network tools."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from deep_coder.config import ModelConfig
from deep_coder.tools.base import create_default_registry
from deep_coder.tools.web import WebFetchTool, WebSearchTool


@pytest.fixture
def post():
    with patch("deep_coder.tools.web.httpx.AsyncClient.post", new_callable=AsyncMock) as mock:
        yield mock


def reply(data):
    return httpx.Response(200, json=data, request=httpx.Request("POST", "https://api.deepseek.com"))


async def test_disabled_by_default(post):
    registry = create_default_registry()
    assert not (await registry.dispatch("web_search", '{"query":"test"}')).success
    assert not any(t["function"]["name"].startswith("web_") for t in registry.to_openai_tools())
    post.assert_not_called()


async def test_search(post):
    post.return_value = reply(
        {"results": [{"title": "标题", "url": "https://example.cn", "snippet": "简介"}]}
    )
    result = await WebSearchTool().execute("文档", 100, model=ModelConfig(api_key="test"))
    assert result.success and "简介" in result.content
    post.assert_awaited_once_with(
        "https://api.deepseek.com/v1/tools/search",
        headers={"Authorization": "Bearer test"},
        json={"query": "文档", "count": 50},
    )


async def test_no_results(post):
    post.return_value = reply({"results": []})
    registry = create_default_registry()
    registry.config.model.api_key = "test"
    registry.config.web_allowed = True
    from deep_coder.client import UsageStats

    registry.usage = UsageStats()
    result = await registry.dispatch("web_search", '{"query":"test"}')
    assert result.success and "No results" in result.content
    assert registry.usage.total_cost == 0


async def test_fetch(post):
    post.return_value = reply({"title": "标题", "content": "123456"})
    result = await WebFetchTool().execute(
        "example.cn", 3, model=ModelConfig(api_key="test", base_url="https://api.deepseek.com/v1/")
    )
    assert result.success and "123" in result.content and "456" not in result.content
    assert post.await_args.args[0] == "https://api.deepseek.com/v1/tools/fetch"
    assert post.await_args.kwargs["json"] == {"url": "https://example.cn"}


@pytest.mark.parametrize("tool", [WebFetchTool(), WebSearchTool()])
@pytest.mark.parametrize(
    "error", [httpx.TimeoutException("timeout"), httpx.HTTPError("unavailable")]
)
async def test_no_external_fallback(post, tool, error):
    post.side_effect = error
    result = await tool.execute("example.cn", model=ModelConfig(api_key="test"))
    assert not result.success
    assert post.await_count == 1


@pytest.mark.parametrize("tool", [WebFetchTool(), WebSearchTool()])
async def test_no_key(post, tool):
    result = await tool.execute("example.cn")
    assert not result.success
    post.assert_not_called()
