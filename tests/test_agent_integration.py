"""Cross-component regression tests using scripted responses and local sockets."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deep_coder.agent.orchestrator import Orchestrator
from deep_coder.agent.task import Plan, Task, TaskStatus
from deep_coder.cli import CommandHandler
from deep_coder.config import Config
from deep_coder.models import ModelRole
from deep_coder.server import DeepCoderServer
from deep_coder.tools.base import ToolResult, create_default_registry


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("deep_coder.cli.SESSIONS_DIR", tmp_path / "sessions")


def call(name, **params):
    return {
        "tool_calls": [
            {
                "id": "1",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(params)},
            }
        ]
    }


class Script:
    def __init__(self, *items):
        self.items = iter(items)
        self.log = []

    async def collect_stream(self, messages, model_role, on_token=None, **kwargs):
        self.log.append((model_role, list(messages)))
        item = next(self.items)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, dict):
            return item
        if on_token:
            await on_token(item)
        return {"content": item}


def build(*replies):
    orch = Orchestrator(Script(*replies), Config(), create_default_registry())
    orch.set_cwd(str(Path.cwd()))
    return orch


def block(data):
    ticks = "```"
    return ticks + "json\n" + json.dumps(data) + "\n" + ticks


def one_task(task_id):
    return block({"plan": "work", "tasks": [{"id": task_id, "description": "work"}]})


COMPLETE = block({"status": "complete"}) + "\nFinal report"


async def test_normal_edit_then_verify():
    path = Path("sample.py")
    path.write_text("value = 1\n")
    o = build(
        one_task("fix"),
        call(
            "edit_file",
            file_path="sample.py",
            old_string="value = 1",
            new_string="value = 2",
        ),
        "Updated sample.py",
        COMPLETE,
    )
    o.set_plan_approval_handler(AsyncMock(return_value="yes"))
    o.set_approve_handler(AsyncMock(return_value=True))
    await o.process("Change value in sample.py")
    assert path.read_text() == "value = 2\n"
    assert o.conversation[-1]["content"] == "Final report"
    assert [role.value for role, _ in o.client.log] == ["flash"] * 4


async def test_explicit_replan_runs_second_round():
    follow_up = block({"status": "continue", "reason": "needs review"}) + "\n" + one_task("review")
    o = build(one_task("first"), "part one", follow_up, "part two", COMPLETE)
    await o.process("Review this project")
    assert "part two" in o.client.log[-1][1][-1]["content"]
    assert o.conversation[-1]["content"] == "Final report"


async def test_denied_write_is_blocked():
    o = build(call("write_file", file_path="sample", content="1"), "No edit")
    deny = AsyncMock(return_value=False)
    await o.worker.execute(Task("A", "write sample"), on_approve=deny)
    deny.assert_awaited_once()
    assert not Path("sample").exists()


async def test_dependency_result_delivered():
    o = build("first result", "second result")
    plan = Plan("normal", [Task("A", "first"), Task("B", "second", depends_on=["A"])])
    await o._execute_plan_with_progress(plan)
    assert plan.is_complete and "first result" in o.client.log[1][1][0]["content"]


async def test_after_retry_continue_dependents():
    o = build(RuntimeError("transient"), "recovered", "finished")
    plan = Plan("retry", [Task("A", "first"), Task("B", "second", depends_on=["A"])])
    await o._execute_plan_with_progress(plan)
    assert plan.tasks[0].status == TaskStatus.COMPLETED
    assert plan.tasks[1].status == TaskStatus.COMPLETED, plan.tasks[1].status


async def test_retry_keeps_error_for_worker():
    o = build(RuntimeError("first failure detail"), "recovered")
    plan = Plan("retry", [Task("A", "first")])
    await o._execute_plan_with_progress(plan)
    assert "first failure detail" in plan.tasks[0].context, plan.tasks[0].context


async def test_retry_obeys_worker_limit():
    o = build()
    o.config.agent.max_workers = 2
    active = peak = 0

    async def execute(task, **kwargs):
        nonlocal active, peak
        if not task.retry_count:
            task.mark_failed("transient")
            return
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        task.mark_completed("done")

    o.worker.execute = execute
    await o._execute_plan_with_progress(Plan("retry", [Task(str(i), "do") for i in range(5)]))
    assert peak <= 2, peak


async def test_newly_unblocked_task_uses_free_slot():
    o = build()
    o.config.agent.max_workers = 2
    events = []
    c_started = asyncio.Event()

    async def execute(task, **kwargs):
        events.append("start " + task.id)
        if task.id == "B":
            try:
                await asyncio.wait_for(c_started.wait(), timeout=0.3)
            except asyncio.TimeoutError:
                pass
        if task.id == "C":
            c_started.set()
        task.mark_completed("done")
        events.append("end " + task.id)

    o.worker.execute = execute
    await o._execute_plan_with_progress(
        Plan(
            "schedule",
            [
                Task("A", "short"),
                Task("B", "long"),
                Task("C", "depends only on A", depends_on=["A"]),
            ],
        )
    )
    assert events.index("start C") < events.index("end B"), events


def test_unstructured_verdict_is_not_success():
    status, _, _ = build()._parse_verdict("The tests failed. Please try again.")
    assert status != "complete", status


async def test_greeting_followed_by_code_request():
    o = build("response")
    await o.process("你好，帮我修复登录接口")
    assert o.client.log[0][0] == ModelRole.PRO, o.client.log[0][0]


async def test_undo_last_change_only():
    o = build()
    p = Path("sample")
    p.write_text("A")
    for text in ("B", "C"):
        result = await o.tool_registry.dispatch(
            "write_file", json.dumps({"file_path": "sample", "content": text})
        )
        assert result.success
    await CommandHandler(o, o.client, o.config).handle("/undo")
    assert p.read_text() == "B", p.read_text()


async def test_round_trip_session():
    o = build()
    cmd = CommandHandler(o, o.client, o.config)
    o.conversation = [{"role": "user", "content": "first request"}]
    await cmd.handle("/save check")
    await cmd.handle("/clear")
    await cmd.handle("/resume check")
    assert o.conversation[-1]["content"] == "first request"


async def test_shell_disabled_stops_dispatch():
    # The tool is replaced by a spy. No command is executed.
    o = build(call("exec_shell", command="echo sample"), "done")
    o.config.shell_allowed = False
    spy = AsyncMock(return_value=ToolResult.ok("sample"))
    o.tool_registry.get("exec_shell").execute = spy
    await o.worker.execute(Task("T", "demo"), on_approve=AsyncMock(return_value=True))
    spy.assert_not_awaited()


async def test_ide_review_command():
    srv = DeepCoderServer(Config())
    srv._registry.dispatch = AsyncMock(return_value=ToolResult.ok("sample diff"))
    srv._client.collect_stream = Script("review response").collect_stream
    async with TestClient(TestServer(srv._app)) as c:
        async with c.ws_connect("/ws") as ws:
            await ws.send_json({"type": "command", "command": "/review"})
            msg = await ws.receive_json(timeout=2)
            assert msg == {"type": "token", "content": "review response"}


async def test_plan_response_on_same_websocket():
    srv = DeepCoderServer(Config())
    srv._client.collect_stream = Script(one_task("r"), "done", COMPLETE).collect_stream
    async with TestClient(TestServer(srv._app)) as c:
        async with c.ws_connect("/ws") as ws:
            await ws.send_json({"type": "chat", "message": "Review project structure"})
            plan = await ws.receive_json(timeout=2)
            assert plan["type"] == "plan_approval", plan
            await ws.send_json(
                {"type": "plan_approval_response", "id": plan["id"], "decision": "no"}
            )
            msg = await ws.receive_json(timeout=2)
            assert msg["type"] == "cost"
            assert not srv._plan_approval_futures
            assert (await ws.receive_json(timeout=2))["type"] == "done"


@pytest.mark.parametrize(
    "deps",
    [
        [("A", ["B"])],
        [("A", []), ("A", [])],
        [("A", ["B"]), ("B", ["A"])],
    ],
)
def test_invalid_graph_rejected_before_dispatch(deps):
    with pytest.raises(ValueError):
        Plan("bad", [Task(k, "do", depends_on=d) for k, d in deps])


async def test_failed_dependency_terminal():
    o = build(RuntimeError("first"), RuntimeError("second"))
    plan = Plan("stop", [Task("A", "one"), Task("B", "two", depends_on=["A"])])
    await o._execute_plan_with_progress(plan)
    assert plan.is_complete and len(plan.failed_tasks) == 2
    assert "Blocked" in plan.tasks[1].error
    assert len(o.client.log) == 2


async def test_worker_timeout_cancels_and_joins():
    o = build()
    cancellations = []

    async def hang(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancellations.append(True)

    o.worker.execute = hang
    o.config.agent.worker_timeout = 0.05
    task = Task("A", "hang")
    await asyncio.wait_for(o._execute_plan_with_progress(Plan("timeout", [task])), 1)
    assert task.status == TaskStatus.FAILED and "timed out" in task.error
    assert len(cancellations) == 2


async def test_worker_not_replayed_after_edit():
    o = build(call("write_file", file_path="t", content="A"), RuntimeError("network"))
    o.config.approval_policy = "auto"
    task = Task("A", "edit")
    await o._execute_plan_with_progress(Plan("edit", [task]))
    assert task.status == TaskStatus.FAILED and task.retry_count == 0
    assert Path("t").read_text() == "A"


async def test_failed_check_overrides_model_verdict():
    o = build(one_task("A"), "done", COMPLETE)
    o.config.approval_policy = "auto"
    o.config.agent.verify_command = 'python -c "raise SystemExit(3)"'
    received = []

    async def output(s):
        received.append(s)

    await o.process("change code", on_token=output)
    assert o.last_status == "unverified"
    assert "exit=3" in "".join(received)
    assert "Final report" not in "".join(received)


async def test_missing_verdict_fails_closed():
    o = build(one_task("A"), "done", "invalid verdict")
    await o.process("review project")
    assert o.last_status == "unverified"
    assert "未通过验收" in o.conversation[-1]["content"]


async def test_declined_replan():
    o = build(one_task("A"), "report", block({"status": "continue"}) + one_task("B"))
    approval = AsyncMock(side_effect=["yes", "no"])
    o.set_plan_approval_handler(approval)
    await o.process("review files")
    assert approval.await_count == 2 and len(o.client.log) == 3
    assert o.last_status == "unverified"


async def test_ide_approves_edit_and_receives_report():
    srv = DeepCoderServer(Config())
    srv._client.collect_stream = Script(
        one_task("t"), call("write_file", file_path="result.txt", content="ok"), "edited", COMPLETE
    ).collect_stream
    async with TestClient(TestServer(srv._app)) as c, c.ws_connect("/ws") as ws:
        await ws.send_json({"type": "chat", "message": "写文件"})
        received = []
        while True:
            event = await ws.receive_json(timeout=2)
            kind = event["type"]
            received.append(event)
            if kind == "plan_approval":
                await ws.send_json(
                    {"type": "plan_approval_response", "id": event["id"], "decision": "yes"}
                )
            elif kind == "approval":
                await ws.send_json(
                    {"type": "approval_response", "id": event["id"], "approved": True}
                )
            elif kind == "done":
                break
        assert Path("result.txt").read_text() == "ok"
        assert {"diff", "task_progress", "token", "cost"} <= {e["type"] for e in received}
        assert any(e.get("content") == "Final report" for e in received)


async def test_cancel_while_awaiting_approval():
    srv = DeepCoderServer(Config())
    srv._client.collect_stream = Script(one_task("t")).collect_stream
    async with TestClient(TestServer(srv._app)) as c, c.ws_connect("/ws") as ws:
        await ws.send_json({"type": "chat", "message": "写文件"})
        assert (await ws.receive_json(timeout=2))["type"] == "plan_approval"
        await ws.send_json({"type": "cancel"})
        assert (await ws.receive_json(timeout=2))["type"] == "error"
        assert not srv._plan_approval_futures
        await ws.send_json({"type": "command", "command": "/cost"})
        assert (await ws.receive_json(timeout=2))["type"] == "done"


async def test_ide_auth(monkeypatch):
    from aiohttp import WSServerHandshakeError

    monkeypatch.setenv("DEEP_CODER_SERVER_TOKEN", "local")
    srv = DeepCoderServer(Config())
    async with TestClient(TestServer(srv._app)) as c:
        with pytest.raises(WSServerHandshakeError) as exc:
            await c.ws_connect("/ws")
        assert exc.value.status == 403
        headers = {"Authorization": "Bearer local"}
        async with c.ws_connect("/ws", headers=headers):
            with pytest.raises(WSServerHandshakeError) as exc:
                await c.ws_connect("/ws", headers=headers)
            assert exc.value.status == 409


async def test_timeout_does_not_replay_an_approval_prompt():
    o = build(call("write_file", file_path="new", content="change"))
    o.config.agent.worker_timeout = 0.1
    wait = asyncio.Event()

    async def pending(*args):
        await wait.wait()

    approve = AsyncMock(side_effect=pending)
    o.set_approve_handler(approve)
    task = Task("A", "write")
    await o._execute_plan_with_progress(Plan("test", [task]))
    assert task.status == TaskStatus.FAILED and task.denied
    assert task.retry_count == 0 and not Path("new").exists()
    approve.assert_awaited_once()


async def test_success_on_other_file_does_not_hide_edit_failure():
    Path("b").write_text("1")
    o = build(
        call("edit_file", file_path="a", old_string="1", new_string="2"),
        call("edit_file", file_path="b", old_string="1", new_string="2"),
        "all done",
    )
    o.config.approval_policy = "auto"
    task = Task("A", "edit two files")
    await o.worker.execute(task)
    assert task.status == TaskStatus.FAILED and "edit_file:a" in task.tool_errors
    assert Path("b").read_text() == "2"


def test_diff_preview_covers_addition_deletion_and_late_changes():
    from deep_coder.agent.worker import _preview_diff

    assert "+hello" in _preview_diff(None, "hello")
    assert "-hello" in _preview_diff("hello", None)
    text = "x\n" * 1000
    patch = _preview_diff(text + "before", text + "after")
    assert "-before" in patch and "+after" in patch
    assert "截断" in _preview_diff(None, text)


async def test_headless_preserves_progress_and_patch_without_rendering(monkeypatch, capsys):
    def unexpected_render(*args, **kwargs):
        pytest.fail("headless execution started terminal rendering")

    monkeypatch.setattr("deep_coder.display.Live", unexpected_render)
    monkeypatch.setattr("deep_coder.agent.worker.print_file_diff", unexpected_render)
    script = Script(
        one_task("fix"),
        call("write_file", file_path="sample.py", content="value = 2\n"),
        "Updated sample.py",
        COMPLETE,
    )
    agent = Orchestrator(script, Config(), create_default_registry(), terminal=False)
    agent.set_cwd(str(Path.cwd()))
    agent.set_approve_handler(AsyncMock(return_value=True))
    agent.on_event = AsyncMock()
    await agent.process("Change value in sample.py")
    assert agent.last_status == "complete"
    events = [call.args[0] for call in agent.on_event.await_args_list]
    assert any(e["type"] == "task_progress" and e["status"] == "completed" for e in events)
    assert any(e["type"] == "diff" and "+value = 2" in e["patch"] for e in events)
    assert not capsys.readouterr().out
