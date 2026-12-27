"""Regression tests using the same service boundary as CLI and IDE."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.test_agent_integration import COMPLETE, block, build, call, one_task

REQUEST = "请修复 sample.py 中的 sub 函数减法错误，保存文件。"
ORIGINAL = "def sub(a, b): return a + b\n"
FIXED = ORIGINAL.replace("+", "-")
PLAN = block(
    {
        "plan": "修改 sample.py 中的 sub 函数",
        "tasks": [
            {
                "id": "change",
                "description": "把 sub 的加法改成减法并保存 sample.py",
                "tools_needed": ["edit_file"],
            }
        ],
    }
)


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    Path("sample.py").write_text(ORIGINAL)


def agent(*responses):
    o = build(*responses)
    o.set_plan_approval_handler(AsyncMock(return_value="yes"))
    o.set_approve_handler(AsyncMock(return_value=True))
    return o


def write(content=FIXED, path="sample.py"):
    return call("write_file", file_path=path, content=content)


@pytest.mark.parametrize(
    "actions",
    [
        [call("read_file", file_path="sample.py")],
        [write(ORIGINAL)],
        [write(), write(ORIGINAL)],
        [write("log", "note.txt")],
    ],
)
async def test_unsubstantiated_regular_edit(actions):
    o = agent(PLAN, *actions, "已修复 sub 函数", COMPLETE)
    await o.process(REQUEST)
    assert o.last_status != "complete"
    assert "未通过验收" in o.conversation[-1]["content"]
    assert Path("sample.py").read_text() == ORIGINAL


async def test_generic_plan_and_passing_check_cannot_replace_change():
    o = agent(one_task("one"), write(), "done", COMPLETE, one_task("two"), "done", COMPLETE)
    await o.process(REQUEST)
    assert o.last_status == "complete"
    o.config.agent.verify_command = 'python -c "print(1)"'
    await o.process("请修改 sample.py 并保存")
    assert o.last_status != "complete"


async def test_no_plan_cannot_claim_edit():
    o = agent("已完成所有修改")
    await o.process(REQUEST)
    assert "未通过验收" in o.conversation[-1]["content"]


async def test_read_only_advice():
    o = agent(one_task("inspect"), "diagnosis", COMPLETE)
    await o.process("解释如何修复 sample.py 的问题，不要修改文件")
    assert o.last_status == "complete"


def durable(*responses):
    from deep_coder.agent.checkpoints import Checkpoints

    o = agent(*responses)
    o.checkpoints = Checkpoints(Path.cwd())
    return o


async def test_recover_dag_from_disk_skips_completed_work():
    import asyncio

    plan = block(
        {
            "plan": "修复并检查",
            "tasks": [
                {"id": "a", "description": "修复 sample.py"},
                {"id": "b", "description": "检查结果", "depends_on": ["a"]},
            ],
        }
    )
    o = durable(plan, write(), "first result")
    stream = o.client.collect_stream

    async def cancel_on_dependency(**kwargs):
        if len(o.client.log) == 3:
            raise asyncio.CancelledError
        return await stream(**kwargs)

    o.client.collect_stream = cancel_on_dependency
    with pytest.raises(asyncio.CancelledError):
        await o.process(REQUEST)
    record = o.checkpoints.load("")
    assert record.status == "interrupted"
    assert "1/2" in await o.workspace_command("/checkpoints", "")
    assert o.checkpoints._path(record.id).stat().st_mode & 0o777 == 0o600
    assert "first result" in record.plan.tasks[0].result
    restored = durable("verified", COMPLETE)
    await restored.workspace_command("/restore", record.id)
    assert len(restored.client.log) == 2
    assert "first result" in restored.client.log[0][1][0]["content"]
    assert restored.last_status == "complete"
    assert restored.checkpoints.load("").status == "complete"
    assert "Final report" in await durable().workspace_command("/restore", "")
    assert Path("sample.py").read_text() == FIXED


async def test_restore_interrupted_native_edit_without_duplicate_write():
    o = durable(PLAN, write(), TimeoutError(), COMPLETE)
    await o.process(REQUEST)
    recovered = durable("verified existing edit", COMPLETE)
    await recovered.workspace_command("/restore", "")
    assert recovered.last_status == "complete"
    assert "不得重复" in recovered.client.log[0][1][0]["content"]
    recovered._on_approve.assert_not_called()
    assert len(recovered.checkpoints.load("").files) == 1


async def test_review_interruption_preserves_verified_dependencies():
    o = durable(PLAN, write(), "ok", RuntimeError("offline"))
    with pytest.raises(RuntimeError):
        await o.process(REQUEST)
    recovered = durable(COMPLETE)
    await recovered.workspace_command("/restore", "")
    assert recovered.last_status == "complete"
    assert len(recovered.client.log) == 1


async def test_rollback_repeated_write_move_delete_and_new_file():
    Path("sample.py").chmod(0o751)
    Path("trash.txt").write_bytes(b"crlf\r\n")
    o = durable(
        one_task("first"),
        write(),
        write("second"),
        write("extra", "extra.py"),
        call("move_file", source="sample.py", destination="moved.py"),
        call("delete_file", file_path="trash.txt"),
        "done",
        COMPLETE,
    )
    await o.process("重命名并整理文件")
    assert o.last_status == "complete"
    assert not Path("sample.py").exists()
    restored = durable()
    assert "4 个文件" in await restored.workspace_command("/rollback", "")
    assert Path("sample.py").read_text() == ORIGINAL
    assert Path("sample.py").stat().st_mode & 0o777 == 0o751
    assert Path("trash.txt").read_bytes() == b"crlf\r\n"
    assert not Path("moved.py").exists() and not Path("extra.py").exists()
    with pytest.raises(ValueError, match="已回滚"):
        await restored.workspace_command("/restore", "")


async def test_rollback_conflict_and_compensation(monkeypatch):
    from deep_coder.tools.base import SnapshotTracker

    o = durable(one_task("first"), write(), write("extra", "extra.py"), "done", COMPLETE)
    await o.process("修改两个文件")
    o.set_approve_handler(AsyncMock(return_value=False))
    assert "取消" in await o.workspace_command("/rollback", "")
    o.set_approve_handler(AsyncMock(return_value=True))
    Path("sample.py").write_text("user edit")
    with pytest.raises(ValueError, match="已修改"):
        await o.workspace_command("/rollback", "")
    assert Path("extra.py").read_text() == "extra"
    Path("sample.py").write_text(FIXED)
    real = SnapshotTracker._restore

    def injected(path, content, mode):
        if path.name == "sample.py":
            raise OSError("disk error")
        real(path, content, mode)

    monkeypatch.setattr(SnapshotTracker, "_restore", staticmethod(injected))
    with pytest.raises(OSError, match="disk error"):
        await o.workspace_command("/rollback", "")
    assert Path("extra.py").read_text() == "extra"
    assert Path("sample.py").read_text() == FIXED


async def test_checkpoint_refuses_unconfirmed_side_effects_and_foreign_paths():
    o = durable(PLAN, write())
    o.set_approve_handler(AsyncMock(return_value=False))
    await o.process(REQUEST)
    with pytest.raises(ValueError, match="不自动重放"):
        await durable().workspace_command("/restore", "")
    with pytest.raises(ValueError, match="无效"):
        o.checkpoints.load("../secret")
    other = durable(PLAN, write(), "ok", COMPLETE)
    await other.process(REQUEST)
    run = other.checkpoints.load("")
    run.files[0].file_path = "/outside"
    other.checkpoints.save(run)
    with pytest.raises(ValueError):
        await other.workspace_command("/rollback", run.id)


async def test_multiple_named_targets_and_review_time_race():
    o = agent(one_task("several"), write(), "done", COMPLETE)
    await o.process("请修改 sample.py 和 second.py")
    assert o.last_status != "complete"
    assert "second.py" in o.conversation[-1]["content"]

    async def race(*args):
        Path("sample.py").write_text("manual")
        return "complete", "", "done"

    o = agent(PLAN, write(ORIGINAL), "done")
    o._verify_and_decide = race
    await o.process(REQUEST)
    assert o.last_status != "complete"
    assert Path("sample.py").read_text() == "manual"


async def test_rollback_only_removes_target_from_history():
    o = durable(
        PLAN, write(), "ok", COMPLETE, one_task("more"), write("extra", "new.py"), "ok", COMPLETE
    )
    await o.process(REQUEST)
    first = o.checkpoints.load("").id
    await o.process("新增 new.py")
    await o.workspace_command("/rollback", first)
    assert Path("sample.py").read_text() == ORIGINAL
    tracker = o.tool_registry.snapshots
    assert tracker.mark() == 1
    assert tracker.undo_last() == str(Path("new.py").resolve())
    assert not Path("new.py").exists()


async def test_restore_honors_current_economy_setting():
    from deep_coder.models import ModelRole

    o = durable(PLAN, write(), "ok", RuntimeError("offline"))
    o.config.agent.routing_mode = "quality"
    with pytest.raises(RuntimeError):
        await o.process(REQUEST)
    restored = durable(COMPLETE)
    restored.config.agent.routing_mode = "economy"
    await restored.workspace_command("/restore", "")
    assert restored.client.log[0][0] == ModelRole.FLASH
    assert restored.last_status == "complete"


async def test_multi_round_checkpoint_restores_and_rolls_back_all_rounds():
    more = block({"status": "continue", "reason": "needs docs"}) + "\n" + one_task("docs")
    o = durable(PLAN, write(), "done", more, write("docs", "note.md"), "docs", COMPLETE)
    await o.process(REQUEST)
    assert o.last_status == "complete"
    run = o.checkpoints.load("")
    assert len(run.previous) == 1 and len(run.summaries) == 2
    assert run.plan.tasks[0].id == "docs"
    assert len(run.files) == 2
    await durable().workspace_command("/rollback", run.id)
    assert Path("sample.py").read_text() == ORIGINAL
    assert not Path("note.md").exists()


async def test_ws_workspace_commands_and_rollback_approval():
    from deep_coder.config import Config
    from deep_coder.server import DeepCoderServer
    from tests.test_routing import running_ide

    o = durable(PLAN, write(), "ok", COMPLETE)
    await o.workspace_command("/context", "add sample.py#sub")
    await o.process(REQUEST)
    run = o.checkpoints.load("")
    server = DeepCoderServer(Config())
    async with running_ide(server) as client, client.ws_connect("/ws") as ws:

        async def send(cmd):
            await ws.send_json({"type": "command", "command": cmd})
            return await ws.receive_json(timeout=3)

        assert run.id in (await send("/checkpoints"))["content"]
        assert (await send("/restore " + run.id))["type"] == "cost"
        assert "Final report" in (await ws.receive_json(timeout=3))["content"]
        assert "sample.py#sub" in (await send("/context list"))["content"]
        approval = await send("/rollback")
        assert approval["tool"] == "rollback"
        assert "sample.py" in approval["arguments"]
        assert Path("sample.py").read_text() == FIXED
        await ws.send_json({"type": "approval_response", "id": approval["id"], "approved": True})
        assert "已回滚" in (await ws.receive_json(timeout=3))["content"]
        assert Path("sample.py").read_text() == ORIGINAL


async def test_cli_workspace_commands():
    from deep_coder.cli import CommandHandler

    o = durable(PLAN, write(), "ok", COMPLETE)
    h = CommandHandler(o, o.client, o.config)
    assert not await h.handle("/context add sample.py:1")
    await o.process(REQUEST)
    assert not await h.handle("/checkpoints")
    o.clear_history()
    assert not await h.handle("/restore")
    assert o.repo.selection == ["sample.py:1"]
    assert not await h.handle("/rollback")
    assert Path("sample.py").read_text() == ORIGINAL


async def test_implicit_request_cannot_claim_files_edited_in_verdict():
    o = agent(one_task("continue"), "ok", block({"status": "complete"}) + "\n已完成修改。")
    await o.process("接着做上面的事")
    assert o.last_status != "complete"
    assert "实际文件修改" in o.conversation[-1]["content"]


MORE = block({"status": "continue", "reason": "需修复减法"}) + "\n" + one_task("again")


@pytest.mark.parametrize(
    "actions",
    [
        [],
        [call("read_file", file_path="sample.py")],
        [write(ORIGINAL)],
        [write(), write(ORIGINAL)],
        [write("log", "note.txt")],
    ],
)
async def test_auto_stops_after_two_rounds_without_target_edit(actions):
    o = agent(
        one_task("one"), *actions, "done", MORE, *actions, "done", MORE, write(), "ok", COMPLETE
    )
    await o.process(REQUEST)
    assert len(o.client.log) == 4 + 2 * len(actions)
    assert o.last_status == "unverified"
    assert "连续两轮" in o.conversation[-1]["content"]
    assert "停止补做" in o.route_summary() and "升级 Pro" not in o.route_summary()
    assert o._on_plan_approval.await_count == 2
    assert Path("sample.py").read_text() == ORIGINAL


async def test_auto_corrective_followup_passes_target_and_recovers():
    o = agent(PLAN, "已修复", MORE, write(), "done", COMPLETE)
    await o.process(REQUEST)
    assert o.last_status == "complete"
    assert "上轮" in o.client.log[3][1][0]["content"]
    assert "sample.py" in o.client.log[3][1][0]["content"]
    assert o._on_plan_approval.await_count == 2
    o._on_approve.assert_awaited_once()
    assert Path("sample.py").read_text() == FIXED


async def test_auto_no_edit_streak_survives_worker_interruption():
    from deep_coder.client import BudgetExceeded

    o = durable(one_task("one"), "done", MORE, BudgetExceeded("paused"))
    with pytest.raises(BudgetExceeded):
        await o.process(REQUEST)
    restored = durable("done", MORE, write(), "ok", COMPLETE)
    await restored.workspace_command("/restore", "")
    assert len(restored.client.log) == 1
    assert "连续两轮" in restored.conversation[-1]["content"]
    assert restored.last_status == "unverified"


async def test_auto_resume_review_does_not_count_same_round_twice():
    from deep_coder.client import BudgetExceeded

    o = durable(one_task("one"), "done", BudgetExceeded("paused"))
    with pytest.raises(BudgetExceeded):
        await o.process(REQUEST)
    restored = durable(MORE, write(), "ok", COMPLETE)
    await restored.workspace_command("/restore", "")
    assert restored.last_status == "complete"
    assert Path("sample.py").read_text() == FIXED


async def test_auto_edit_followed_by_read_only_review_can_finish():
    o = agent(one_task("one"), "done", MORE, write(), "ok", MORE, "reviewed", COMPLETE)
    await o.process(REQUEST)
    assert o.last_status == "complete"
    assert "停止补做" not in o.route_summary()
    assert Path("sample.py").read_text() == FIXED


async def test_partial_edit_across_rounds_does_not_stop_auto():
    o = agent(
        one_task("one"),
        "done",
        MORE,
        write(),
        "fixed",
        MORE,
        write("second", "second.py"),
        "added second",
        COMPLETE,
    )
    await o.process("请修改 sample.py 和 second.py")
    assert o.last_status == "complete"
    assert [d["net_files"] for d in o.last_rounds] == [0, 1, 2]
    assert not o.last_rounds[1]["edit_gap"]


async def test_edit_diagnostics_count_attempts_without_recording_content():
    missing = call("edit_file", file_path="sample.py", old_string="private", new_string="other")
    o = agent(PLAN, missing, "failed", COMPLETE)
    await o.process(REQUEST)
    assert o.last_rounds == [
        dict(
            write_attempts=1,
            unresolved_tool_errors=1,
            net_files=0,
            edit_gap="没有成功的文件写入",
            failure_code="tool_error",
            file_issue="no_write",
            tool_errors={"edit_mismatch": 1},
        )
    ]


async def test_auto_corrective_followup_still_needs_approval():
    o = agent(PLAN, "no edit", MORE, write())
    o.set_approve_handler(AsyncMock(return_value=False))
    await o.process(REQUEST)
    assert o.last_denied and o.last_status == "unverified"
    assert Path("sample.py").read_text() == ORIGINAL
    assert len(o.client.log) == 4


async def test_old_checkpoint_discards_stale_result_and_keeps_retry_count():
    import json

    from deep_coder.agent.task import TaskStatus

    o = durable(one_task("task"), RuntimeError("first"), RuntimeError("second"), COMPLETE)
    await o.process(REQUEST)
    store = o.checkpoints
    path = store._path(o.last_run_id)
    saved = json.loads(path.read_text())
    plan = saved["run"]["plan"]
    plan.pop("diagnostics")
    item = plan["tasks"][0]
    item.pop("write_attempts")
    item["result"] = "stale result"
    path.write_text(json.dumps(saved))
    run = store.load(o.last_run_id)
    task = run.plan.tasks[0]
    assert task.status == TaskStatus.FAILED and task.error == "second"
    assert task.result is None and task.write_attempts == 0
    run.prepare_resume()
    assert task.status == TaskStatus.PENDING and task.retry_count == 1
    assert task.result is task.error is None
