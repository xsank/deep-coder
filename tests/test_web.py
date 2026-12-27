"""Tests for tools/web.py — pure functions and tool properties."""

from __future__ import annotations

from deep_coder.tools.web import (
    WebFetchTool,
    WebSearchTool,
)


class TestWebSearchTool:
    def test_properties(self):
        tool = WebSearchTool()
        assert tool.name == "web_search"
        assert tool.is_read_only is True
        assert tool.requires_approval is True
        assert "query" in tool.parameters["properties"]

    async def test_empty_query(self):
        tool = WebSearchTool()
        result = await tool.execute(query="")
        assert not result.success
        assert "empty" in result.content.lower()

    async def test_whitespace_query(self):
        tool = WebSearchTool()
        result = await tool.execute(query="   ")
        assert not result.success


class TestWebFetchTool:
    def test_properties(self):
        tool = WebFetchTool()
        assert tool.name == "web_fetch"
        assert tool.is_read_only is True
        assert tool.requires_approval is True
        assert "url" in tool.parameters["properties"]

    async def test_empty_url(self):
        tool = WebFetchTool()
        result = await tool.execute(url="")
        assert not result.success
        assert "empty" in result.content.lower()

    async def test_unsupported_scheme(self):
        tool = WebFetchTool()
        result = await tool.execute(url="ftp://example.com")
        assert not result.success
        assert "unsupported" in result.content.lower()
