"""Recovery at the handoff from generation to approval and review."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deep_coder import cli
from deep_coder.agent.drafts import MAX_BYTES, Draft
from deep_coder.client import BudgetExceeded
from tests.test_agent_integration import COMPLETE, call
from tests.test_generation import BODY, END, NAME, SVG, part
from tests.test_task_runs import durable

REQUEST = f"请绘制自包含的 SVG 肖像并保存为 {NAME}"
DRAWING = SVG + BODY + END
WRITE = call("write_file", file_path=NAME, content=DRAWING)
ARGS = WRITE["tool_calls"][0]["function"]["arguments"]


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.mark.parametrize("answer", ["y", "Ｙ", "Yes", "同意", "允许", "确认"])
async def test_cli_short_preview_does_not_hide_target_or_dump_whole_write(
    monkeypatch, capsys, answer
):
    Path(NAME).write_text("prior")
    args = json.dumps(dict(file_path=NAME, content="a" * 1000 + "MIDDLE" + "b" * 1000))
    monkeypatch.setattr(cli, "_confirm", AsyncMock(side_effect=["oops", answer]))
    assert await cli._ask_approval("write_file", args) is True
    shown = capsys.readouterr().out
    assert "覆盖已有文件" in shown and NAME in shown and "2,006" in shown
    assert "MIDDLE" not in shown and "未识别" in shown
    assert Path(NAME).read_text() == "prior"


@pytest.mark.parametrize("answer,result", [("n", False), ("拒绝", False), ("", None)])
async def test_view_only_is_not_consent(monkeypatch, capsys, answer, result):
    args = json.dumps(dict(file_path=NAME, content="a" * 1000 + "MIDDLE\x1b[31m" + "b" * 1000))
    monkeypatch.setattr(cli, "_confirm", AsyncMock(side_effect=["v", answer]))
    assert await cli._ask_approval("write_file", args) is result
    shown = capsys.readouterr().out
    assert "新建文件" in shown and "MIDDLE" in shown and "\x1b[31m" not in shown
    assert not Path(NAME).exists()


@pytest.mark.parametrize("end", [EOFError(), KeyboardInterrupt()])
async def test_cli_interrupted_approval_never_allows_write(end, monkeypatch):
    monkeypatch.setattr(cli.PromptSession, "prompt_async", AsyncMock(side_effect=end))
    assert await cli._ask_approval("write_file", ARGS) is None
    assert await cli._ask_approval("exec_shell", '{"command":"echo hi"}') is False


@pytest.mark.parametrize("responses", [(WRITE,), (part(1, SVG), part(2, BODY + END, True))])
async def test_pending_persists_complete_output_requires_new_approval_and_no_regeneration(
    responses,
):
    Path(NAME).write_text("original")
    o = durable(*responses)
    o._on_approve.return_value = None
    await o.process(REQUEST)
    assert o.last_failure_code == "approval_pending" and not o.last_denied
    assert o.last_task_outcomes[0]["write_attempts"] == 0
    saved = o.checkpoints.load("")
    assert saved.plan.tasks[0].draft.ready == DRAWING
    assert not saved.files and Path(NAME).read_text() == "original"
    assert f"/restore {saved.id}" in saved.message and "无需重新生成" in saved.message
    r = durable(COMPLETE)
    r.config.approval_policy = "auto"
    await r.workspace_command("/restore", saved.id)
    assert len(r.client.log) == 1 and r.last_status == "complete"
    r._on_approve.assert_awaited_once()
    assert json.loads(r._on_approve.await_args.args[1]) == json.loads(ARGS)
    assert Path(NAME).read_text() == DRAWING
    assert r.checkpoints.load(saved.id).plan.tasks[0].draft is None
    assert r.last_rounds[0]["write_attempts"] == 1
    r.config.approval_policy = "on-request"
    await r.workspace_command("/rollback", saved.id)
    assert Path(NAME).read_text() == "original"


@pytest.mark.parametrize("action", ["modify", "deny", "hidden"])
async def test_pending_write_never_bypasses_scope_or_denial(action):
    o = durable(WRITE)
    o._on_approve.return_value = None
    await o.process(REQUEST)
    r = durable()
    if action == "modify":
        Path(NAME).write_text("new")
    if action == "hidden":
        r.tool_registry.hidden_tools.add("write_file")
    r._on_approve.return_value = False
    await r.workspace_command("/restore", "")
    assert not r.client.log
    if action == "modify":
        assert r.last_failure_code == "snapshot_conflict" and Path(NAME).read_text() == "new"
    else:
        assert r.last_denied and not Path(NAME).exists()
        with pytest.raises(ValueError, match="拒绝"):
            await durable().workspace_command("/restore", "")
    assert r._on_approve.await_count == int(action == "deny")


async def test_approval_timeout_preserves_draft_without_second_prompt():
    o = durable(WRITE)
    o.config.agent.worker_timeout = 0.08

    async def wait(*_):
        await asyncio.Event().wait()

    o._on_approve.side_effect = wait
    await o.process(REQUEST)
    assert o.last_failure_code == "approval_pending"
    assert o._on_approve.await_count == 1 and not Path(NAME).exists()
    assert o.checkpoints.load("").plan.tasks[0].draft.ready == DRAWING


@pytest.mark.parametrize(
    "ready", ["", True, [], "z" * (MAX_BYTES + 1)], ids=["empty", "bool", "array", "too_large"]
)
def test_bad_ready_checkpoint_rejected(ready):
    with pytest.raises(ValueError):
        Draft.load(dict(path=NAME, version="absent", ready=ready))


async def test_json_whitespace_repairs_in_different_mode_without_second_write():
    o = durable(part(1, DRAWING, True), "  ", '{"status":"COMPLETE","reason":"","report":"ok"}')
    spy = AsyncMock(wraps=o.client.collect_stream)
    o.client.collect_stream = spy
    await o.process(REQUEST)
    assert o.last_status == "complete" and o.last_review_repairs == 1
    _, first, repair = spy.await_args_list
    assert first.kwargs["json_output"] and not first.kwargs["direct_output"]
    assert not repair.kwargs["json_output"] and repair.kwargs["direct_output"]
    assert "SVG 结构校验通过" in str(repair.kwargs["messages"])
    assert o.last_rounds[0]["review_issue"] == "empty_response"
    assert o.last_rounds[0]["write_attempts"] == 1


@pytest.mark.parametrize(
    "item,kind",
    [
        (" ", "empty_response"),
        ("private", "invalid_json"),
        ('{"status":"complete","report":true}', "invalid_schema"),
    ],
)
async def test_double_invalid_review_reports_saved_artifact_and_restores_only_review(item, kind):
    o = durable(part(1, DRAWING, True), item, item)
    await o.process(REQUEST)
    assert o.last_status == "unverified" and o.last_failure_code == "invalid_review"
    assert o.last_rounds[0]["review_issue"] == o.last_rounds[0]["repair_issue"] == kind
    saved = o.checkpoints.load("")
    assert saved.plan.diagnostics["failure_code"] == "invalid_review"
    assert (
        NAME in saved.message
        and "5 个元素" in saved.message
        and f"/restore {saved.id}" in saved.message
    )
    assert "private" not in saved.message
    before = Path(NAME).stat()
    r = durable(COMPLETE)
    await r.workspace_command("/restore", saved.id)
    assert r.last_status == "complete" and len(r.client.log) == 1
    assert "Runtime evidence:" in str(r.client.log[0][1])
    assert not r._on_approve.await_count and Path(NAME).stat().st_mtime_ns == before.st_mtime_ns
    assert Path(NAME).read_text() == DRAWING


async def test_invalid_review_does_not_claim_a_file_after_external_change():
    o = durable(part(1, DRAWING, True), " ", " ")
    stream = o.client.collect_stream

    async def race(*a, **kw):
        reply = await stream(*a, **kw)
        if len(o.client.log) == 3:
            Path(NAME).write_text("manual")
        return reply

    o.client.collect_stream = race
    await o.process(REQUEST)
    assert o.last_failure_code == "snapshot_conflict"
    assert "已写入" not in o.conversation[-1]["content"]


async def test_review_budget_never_regenerates():
    o = durable(part(1, DRAWING, True), " ", BudgetExceeded("stop"))
    with pytest.raises(BudgetExceeded):
        await o.process(REQUEST)
    r = durable(COMPLETE)
    await r.workspace_command("/restore", "")
    assert r.last_status == "complete" and not r._on_approve.await_count and len(r.client.log) == 1
