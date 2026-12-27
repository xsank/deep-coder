"""No network access. Check request contracts, cancellation, approvals and billing."""

import asyncio
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock
from zipfile import ZipFile

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from deep_coder.agent.task import Task, TaskStatus
from deep_coder.agent.worker import Worker
from deep_coder.client import DeepSeekClient, UsageStats
from deep_coder.config import Config, ModelConfig
from deep_coder.models import ModelRole
from deep_coder.server import DeepCoderServer
from deep_coder.tool_commands import run_remote_command
from deep_coder.tools.base import create_default_registry
from deep_coder.tools.documents import _estimate_pages
from scripts.smoke_deepseek import sample_pdf


def response(data, status=200):
    return httpx.Response(status, json=data)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEEP_CODER_SERVER_TOKEN", raising=False)
    cfg = Config(
        web_allowed=True,
        documents_allowed=True,
        model=ModelConfig(api_key="test", base_url="https://api.deepseek.com/v1/"),
    )
    registry = create_default_registry()
    registry.config = cfg
    registry.usage = UsageStats()
    Path("sample.pdf").write_bytes(sample_pdf())
    Path("bug.png").write_bytes(b"example png")
    registry.client = AsyncMock()
    registry.client.chat_complete.return_value = {"content": "Answer"}
    return registry


@pytest.fixture(autouse=True)
def post(monkeypatch):
    post = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return post


@pytest.fixture(autouse=True)
def delete(monkeypatch):
    remove = AsyncMock(return_value=response({"deleted": True}))
    monkeypatch.setattr(httpx.AsyncClient, "delete", remove)
    return remove


def test_session_flags_and_project_grants(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("deep_coder.config.GLOBAL_CONFIG_FILE", tmp_path / "missing")
    folder = tmp_path / ".deep-coder"
    folder.mkdir()
    cfg = folder / "config.toml"
    cfg.write_text("documents_allowed=true\nweb_allowed=true\n")
    assert not Config.load().documents_allowed and not Config.load().web_allowed
    assert Config.load(documents=True).documents_allowed
    cfg.write_text("documents_allowed=false\n")
    assert not Config.load(documents=True).documents_allowed


async def test_scopes_are_independent(registry, post):
    registry.config.documents_allowed = False
    schema = {t["function"]["name"] for t in registry.to_openai_tools()}
    assert {"web_fetch", "web_search"} <= schema and not {"ocr", "parse_document"} & schema
    for name in ("ocr", "parse_document"):
        assert not (await registry.dispatch(name, '{"file_path":"sample.pdf"}')).success
    registry.config.documents_allowed = True
    registry.config.web_allowed = False
    schema = {t["function"]["name"] for t in registry.to_openai_tools()}
    assert {"ocr", "parse_document"} <= schema and not {"web_fetch", "web_search"} & schema
    post.assert_not_called()


@pytest.mark.parametrize(
    "file",
    [
        "../outside.pdf",
        ".env.pdf",
        "missing.png",
        ".deep-coder/config.toml",
        "link.png",
        "big.pdf",
        "main.py",
    ],
)
async def test_upload_paths_checked_before_sending(file, registry, post):
    Path("main.py").write_text("print(1)")
    Path("link.png").symlink_to("bug.png")
    with Path("big.pdf").open("wb") as f:
        f.truncate(101 * 1024**2)
    for name in ("ocr", "parse_document"):
        assert not (await registry.dispatch(name, json.dumps({"file_path": file}))).success
    post.assert_not_called()


async def test_ocr_pages_and_billing(registry, post):
    post.return_value = httpx.Response(
        200,
        content=b"\n\n"
        + json.dumps(
            {
                "page_count": 2,
                "pages": [
                    {"index": 1, "text": "second", "finish_reason": "length"},
                    {"index": 0, "text": "first", "finish_reason": "stop"},
                ],
                "usage": {"input_tokens": 30000, "output_tokens": 20000},
            }
        ).encode(),
    )
    result = await registry.dispatch(
        "ocr", '{"file_path":"bug.png","purpose":"rich_layout_recognition"}'
    )
    assert result.success and result.content.index("first") < result.content.index("second")
    assert result.metadata["truncated"] and "不完整" in result.content
    assert registry.usage.total_cost == 0.003 and not registry.usage.total_requests
    args, kwargs = post.await_args
    assert args[0] == "https://api.deepseek.com/v1/tools/ocr"
    assert kwargs["data"] == {"purpose": "rich_layout_recognition"}
    assert kwargs["files"]["file"][:2] == ("bug.png", b"example png")
    assert kwargs["headers"] == {"Authorization": "Bearer test"}


@pytest.mark.parametrize(
    "status,data",
    [
        (200, {"error": {"message": "OCR did not finish in time"}}),
        (400, {"error": {}}),
        (402, {}),
        (413, {}),
        (429, {}),
        (503, {}),
        (200, {"page_count": 0, "pages": []}),
    ],
)
async def test_ocr_errors_are_unbilled(registry, post, status, data):
    post.return_value = response(data, status)
    result = await registry.dispatch("ocr", '{"file_path":"bug.png"}')
    assert not result.success and not registry.usage.total_cost
    assert "Bearer" not in result.content


def test_local_page_estimates():
    assert _estimate_pages(".pdf", sample_pdf()) == 1
    assert _estimate_pages(".doc", b"legacy") is None
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("docProps/app.xml", "<Properties><Pages>11</Pages></Properties>")
        z.writestr("ppt/slides/slide1.xml", "test")
        z.writestr("ppt/slides/slide2.xml", "test")
    assert _estimate_pages(".pptx", stream.getvalue()) == 2
    assert _estimate_pages(".docx", stream.getvalue()) == 11


async def test_file_reference_and_cleanup(registry, post, delete):
    post.return_value = response({"id": "file-api-abc"})
    result = await run_remote_command(
        registry, "/parse", "--layout sample.pdf -- 提取表格", AsyncMock(return_value=True)
    )
    assert result.success and result.content == "Answer"
    assert registry.usage.document_pages == 1 and registry.usage.total_cost == 0.0015
    args, kwargs = post.await_args
    assert args[0] == "https://api.deepseek.com/files"
    assert kwargs["data"] == {
        "purpose": "rich_layout_recognition",
        "expires_after[anchor]": "created_at",
        "expires_after[seconds]": "3600",
    }
    chat = registry.client.chat_complete.await_args.kwargs
    assert chat["model_role"] == ModelRole.FLASH
    assert chat["messages"][-1]["content"] == [
        {"type": "file", "file_id": "file-api-abc"},
        {"type": "text", "text": "提取表格"},
    ]
    assert delete.await_args.args[0] == "https://api.deepseek.com/files/file-api-abc"


async def test_automatic_user_data_mode(registry, post):
    Path("list.xlsx").write_bytes(b"mocked input")
    post.return_value = response({"id": "file-api-table"})
    result = await registry.dispatch("parse_document", '{"file_path":"list.xlsx"}')
    assert result.success and post.await_args.kwargs["data"]["purpose"] == "user_data"
    assert not registry.usage.tool_cost


async def test_charge_survives_answer_failure_and_cleanup_warning(registry, post, delete):
    post.return_value = response({"id": "file-api-failed"})
    delete.return_value = response({}, 503)
    registry.client.chat_complete.side_effect = RuntimeError("预算已用完")
    result = await registry.dispatch("parse_document", '{"file_path":"sample.pdf"}')
    assert not result.success and "预算" in result.content and "未确认" in result.content
    assert registry.usage.total_cost == 0.0015 and registry.usage.pending_file_cleanup == 1
    delete.assert_awaited_once()


async def test_cancel_still_deletes(registry, post, delete):
    post.return_value = response({"id": "file-api-cancel"})
    registry.client.chat_complete.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await registry.dispatch("parse_document", '{"file_path":"sample.pdf"}')
    delete.assert_awaited_once()


async def test_file_id_cannot_redirect_cleanup(registry, post, delete):
    post.return_value = response({"id": "../../files/other"})
    result = await registry.dispatch("parse_document", '{"file_path":"sample.pdf"}')
    assert not result.success
    delete.assert_not_called()
    registry.client.chat_complete.assert_not_called()


async def test_budget_preflight_and_reset(registry, post):
    registry.usage.budget_cny = 0.001
    for name, args in [
        ("web_search", '{"query":"test"}'),
        ("ocr", '{"file_path":"sample.pdf"}'),
        ("parse_document", '{"file_path":"sample.pdf"}'),
    ]:
        result = await registry.dispatch(name, args)
        assert not result.success and "预算" in result.content
    post.assert_not_called()
    registry.usage.ocr_pages = 3
    registry.usage.reset()
    assert not registry.usage.total_cost and registry.usage.budget_cny == 0.001


async def test_search_body_and_images(registry, post):
    post.return_value = response(
        {
            "results": [
                {
                    "title": "A",
                    "url": "https://example.com",
                    "summary": "brief",
                    "image": {"originurl": "https://img.example.com/1", "image_alt": "result"},
                    "content": [
                        {"type": "text", "text": "details"},
                        {"type": "image", "img_url": "img2"},
                    ],
                }
            ]
        }
    )
    result = await registry.dispatch(
        "web_search",
        json.dumps(
            {
                "search_type": "image_to_image",
                "image_url": "https://example.org/image.jpg",
                "need_content": True,
            }
        ),
    )
    assert result.success and "details" in result.content and "img2" in result.content
    assert "https://img.example.com/1" in result.content
    assert post.await_args.kwargs["json"] == {
        "count": 5,
        "need_content": True,
        "type": "image_to_image",
        "image": {"url": "https://example.org/image.jpg"},
    }
    assert registry.usage.total_cost == 0.005
    post.return_value = response({"content": ""})
    assert not (await registry.dispatch("web_fetch", '{"url":"example.com"}')).success
    assert registry.usage.total_cost == 0.005


async def test_remote_approval_is_not_a_read_grant(registry, post):
    client = DeepSeekClient(registry.config)
    client.collect_stream = AsyncMock(
        return_value={
            "tool_calls": [
                {"id": "a", "function": {"name": "ocr", "arguments": '{"file_path":"bug.png"}'}}
            ]
        }
    )
    approve = AsyncMock(return_value=False)
    try:
        worker = Worker(client, registry, registry.config)
        task = Task("a", "ocr")
        await worker.execute(task, on_approve=approve)
        assert task.status == TaskStatus.FAILED and task.denied
        display = json.loads(approve.await_args.args[1])
        assert display["接收服务"] == "api.deepseek.com" and "上传完整文件" in display["操作"]
        assert not (await run_remote_command(registry, "/ocr", "bug.png", approve)).success
        post.assert_not_called()
    finally:
        await client.aclose()


async def test_ide_direct_command_approval(registry, post):
    post.return_value = response(
        {
            "page_count": 1,
            "pages": [{"index": 0, "text": "[error] diagnostic", "finish_reason": "stop"}],
        }
    )
    server = DeepCoderServer(registry.config)
    async with TestClient(TestServer(server._app)) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "command", "command": "/ocr bug.png"})
        request = await ws.receive_json(timeout=2)
        assert request["type"] == "approval" and request["tool"] == "ocr"
        post.assert_not_called()
        await ws.send_json({"type": "approval_response", "id": request["id"], "approved": True})
        assert (await ws.receive_json(timeout=2))["cost"] == 0.0015
        message = await ws.receive_json(timeout=2)
        assert message["type"] == "done" and message["plain"]
        assert "[error] diagnostic" in message["content"]
