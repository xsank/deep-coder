"""Adaptive routing must reduce calls without weakening evidence or approval."""

from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession, web

from deep_coder.agent.routing import FLASH, PRO, choose_route, needs_pro_review, skill_role
from deep_coder.agent.task import Plan, Task
from deep_coder.cli import CommandHandler, main
from deep_coder.config import Config
from deep_coder.server import DeepCoderServer
from deep_coder.tools.base import ToolResult
from tests.test_agent_integration import COMPLETE, Script, block, build, call, one_task

CHANGE = "把 sample.py 中的 value 从 1 改为 2"
EDIT = call("edit_file", file_path="sample.py", old_string="value = 1", new_string="value = 2")
MORE = block({"status": "continue", "reason": "需要补做"}) + "\n" + one_task("next")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DEEP_CODER_MODE", raising=False)
    monkeypatch.setattr("deep_coder.config.GLOBAL_CONFIG_FILE", tmp_path / "global.toml")
    Path("sample.py").write_text("value = 1\n")


def roles(agent):
    return [role for role, _ in agent.client.log]


@pytest.mark.parametrize(
    ("prompt", "shortcut", "target"),
    [
        (CHANGE, "edit", "sample.py"),
        ("把src/app.ts里的常量设为 42", "edit", "src/app.ts"),
        ("Change the title in README.md to Hello", "edit", "README.md"),
        ("查看 sample.py", "read", "sample.py"),
        ("如何把 sample.py 的值改成 2？", "", ""),
        ("Explain how to change sample.py to use value 2", "", ""),
        ("列出 src 目录", "read", ""),
        ("explain preview.ts", "read", "preview.ts"),
        ("联网搜索 Python asyncio", "search", ""),
        ("OCR docs/test.pdf", "ocr", ""),
        ("Change value in sample.py", "", ""),
        ("把 ../sample.py 的值改为 2", "", ""),
        ("把 a.py 和 b.py 的值改成 3", "", ""),
        (CHANGE + "，然后运行测试", "", ""),
        ("查看 src/a.py 并修改注释", "", ""),
        ("解释 OCR 的作用", "", ""),
        ("修复 CI", "", ""),
    ],
)
def test_local_decision(prompt, shortcut, target):
    route = choose_route(prompt, "auto")
    assert (route.shortcut, route.target) == (shortcut, target)
    assert route.planner == route.executor == route.reviewer == FLASH


@pytest.mark.parametrize(
    "prompt",
    [
        "把 auth.py 的超时改成 30",
        "重构项目",
        "修复登录和支付",
        "DB migration",
        "review the API",
        "并发死锁",
        "x" * 1201,
    ],
)
def test_risk_overrides_shortcuts(prompt):
    route = choose_route(prompt, "auto")
    assert (route.planner, route.executor, route.reviewer) == (PRO, FLASH, PRO)
    assert not route.shortcut
    route = choose_route(prompt, "economy")
    assert route.planner == route.executor == route.reviewer == route.retry_role() == FLASH


def test_dynamic_review_and_ignored_untrusted_fields():
    task = Task.from_dict(
        {"id": "a", "description": "edit", "allowed_tools": [], "used_tools": ["git_commit"]}
    )
    plan = Plan("normal", [task])
    assert task.allowed_tools is None and not needs_pro_review(plan)
    task.changed_files.add("app/login.ts")
    assert needs_pro_review(plan)
    task.changed_files.clear()
    task.used_tools.add("git_commit")
    assert needs_pro_review(plan)
    assert needs_pro_review(Plan("batch", [Task(str(i), "read") for i in range(5)]))


async def test_quick_read_has_no_planner_or_reviewer():
    o = build(call("read_file", file_path="sample.py"), "value = 1")
    await o.process("解释 sample.py")
    assert o.last_status == "complete" and roles(o) == [FLASH, FLASH]
    assert o.conversation[-1]["content"] == "value = 1"
    assert "本地规划" in o.model_summary() and "只读结果" in o.model_summary()
    o.clear_history()
    assert not o.route_summary()


async def test_quick_edit_needs_approval_and_patch_review():
    o = build(EDIT, "已修改", COMPLETE)
    approve_plan = AsyncMock(return_value="yes")
    approve = AsyncMock(return_value=True)
    o.set_plan_approval_handler(approve_plan)
    o.set_approve_handler(approve)
    await o.process(CHANGE)
    approve_plan.assert_awaited_once()
    approve.assert_awaited_once()
    assert roles(o) == [FLASH, FLASH, FLASH]
    assert "+value = 2" in o.client.log[-1][1][-1]["content"]
    assert o.last_status == "complete"


@pytest.mark.parametrize("exit_code", [0, 1])
async def test_mandatory_check_controls_fast_completion(exit_code):
    o = build(EDIT, "已修改", COMPLETE)
    o.config.agent.verify_command = f"exit {exit_code}"
    approve = AsyncMock(return_value=True)
    o.set_approve_handler(approve)
    await o.process(CHANGE)
    assert [c.args[0] for c in approve.await_args_list] == ["edit_file", "exec_shell"]
    assert (o.last_status == "complete") == (exit_code == 0)
    assert roles(o) == [FLASH, FLASH] + ([PRO] if exit_code else [])
    assert "必跑检查" in o.route_summary()


async def test_denied_local_plan_costs_nothing():
    o = build()
    o.set_plan_approval_handler(AsyncMock(return_value="no"))
    await o.process(CHANGE)
    assert o.last_status == "rejected" and not roles(o)


async def test_user_revision_can_raise_risk_before_work():
    o = build(one_task("task"), "ok", COMPLETE)
    o.set_plan_approval_handler(AsyncMock(side_effect=["同时检查登录权限", "yes"]))
    await o.process(CHANGE)
    assert roles(o) == [PRO, FLASH, PRO]


@pytest.mark.parametrize(
    ("request_text", "action"),
    [
        (CHANGE, call("read_file", file_path="another.py")),
        (CHANGE, call("edit_file", file_path="another.py", old_string="1", new_string="2")),
        (CHANGE, call("write_file", file_path="sample.py", content="no")),
        ("解释 sample.py", EDIT),
        ("解释 sample.py", call("read_file", file_path="another.py")),
    ],
)
async def test_model_cannot_widen_shortcut_scope(request_text, action):
    Path("another.py").write_text("1")
    o = build(action)
    o.config.approval_policy = "auto"
    await o.process(request_text)
    assert o.last_status != "complete" and roles(o) == [FLASH]
    assert Path("sample.py").read_text() == "value = 1\n"
    assert Path("another.py").read_text() == "1"


async def test_revision_keeps_scope():
    o = build(EDIT, "done", MORE, call("write_file", file_path="other.py", content="no"))
    o.config.approval_policy = "auto"
    approval = AsyncMock(return_value="yes")
    o.set_plan_approval_handler(approval)
    await o.process(CHANGE)
    assert roles(o) == [FLASH, FLASH, FLASH, PRO]
    assert approval.await_count == 2 and not Path("other.py").exists()
    assert o.last_status != "complete"


@pytest.mark.parametrize("request_text", [CHANGE, "解释 sample.py"])
async def test_unsupported_completion_cannot_pass(request_text):
    o = build("已完成", "已完成", COMPLETE)
    await o.process(request_text)
    assert roles(o) == [FLASH, PRO, PRO]
    assert o.last_status != "complete"


async def test_reverted_edit_is_not_a_change():
    revert = call(
        "edit_file", file_path="sample.py", old_string="value = 2", new_string="value = 1"
    )
    o = build(EDIT, revert, "done", COMPLETE)
    o.config.approval_policy = "auto"
    await o.process(CHANGE)
    assert o.last_status != "complete"
    assert Path("sample.py").read_text() == "value = 1\n"


@pytest.mark.parametrize("prompt", ["联网搜索 python", "识别截图 sample.png"])
async def test_disabled_tools_do_not_incur_chat_cost(prompt):
    o = build()
    reply = await o.process(prompt)
    assert "未启用" in reply and not roles(o)


async def test_external_request_is_not_replayed(monkeypatch):
    o = build(call("web_search", query="python"), TimeoutError(), MORE)
    o.config.web_allowed = True
    o.set_approve_handler(AsyncMock(return_value=True))
    search = AsyncMock(return_value=ToolResult.ok("ok", result_count=1))
    monkeypatch.setattr(o.tool_registry.get("web_search"), "execute", search)
    await o.process("联网搜索 python")
    search.assert_awaited_once()
    assert roles(o) == [FLASH, FLASH, PRO]
    assert o.last_status != "complete"


async def test_timeout_after_change_does_not_replay():
    o = build(EDIT, TimeoutError(), MORE)
    o.config.approval_policy = "auto"
    await o.process(CHANGE)
    assert roles(o) == [FLASH, FLASH, PRO]
    assert o.last_status != "complete" and "不自动重放" in o.conversation[-1]["content"]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("auto", [FLASH, FLASH, PRO, PRO]),
        ("economy", [FLASH] * 4),
        ("quality", [PRO] * 4),
    ],
)
async def test_retry_model_is_local_to_the_task(mode, expected):
    o = build(one_task("first"), RuntimeError("retry"), "recovered", COMPLETE)
    o.config.agent.routing_mode = mode
    await o.process("修复样例")
    assert o.last_status == "complete" and roles(o) == expected
    assert o.config.agent.routing_mode == mode


async def test_auto_repairs_malformed_plan_and_review():
    o = build(block({"tasks": []}), one_task("task"), "work", COMPLETE)
    await o.process("修复样例")
    assert roles(o) == [FLASH, PRO, FLASH, PRO]
    for invalid in ("done", block({"status": "complete"}), block({"status": "continue"})):
        o = build(one_task("task"), "work", invalid, COMPLETE)
        await o.process("修复样例")
        assert roles(o) == [FLASH, FLASH, FLASH, PRO]
        assert o.last_status == "complete"


async def test_failed_review_upgrades_next_round_only():
    o = build(one_task("task"), "first", MORE, "second", COMPLETE, "hello")
    await o.process("修复样例")
    assert roles(o) == [FLASH, FLASH, FLASH, PRO, PRO]
    await o.process("今天怎么样")
    assert roles(o)[-1] == FLASH and "补做" not in o.route_summary()


async def test_sensitive_path_discovered_during_execution():
    o = build(
        one_task("task"), call("write_file", file_path="login.py", content="1"), "ok", COMPLETE
    )
    o.config.approval_policy = "auto"
    await o.process("补充文件")
    assert roles(o) == [FLASH, FLASH, FLASH, PRO]


async def test_mode_command_keeps_invalid_value_out():
    o = build(one_task("task"), "ok", COMPLETE)
    handler = CommandHandler(o, o.client, o.config)
    await handler.handle("/mode quality")
    await handler.handle("/mode invalid")
    await handler.handle("/model")
    await o.process(CHANGE)
    assert roles(o) == [PRO] * 3
    await handler.handle("/mode economy")
    assert skill_role(o.config, "/review", "login") == FLASH
    await handler.handle("/mode auto")
    assert skill_role(o.config, "/review", "") == PRO


def test_configuration_precedence(monkeypatch):
    Path("global.toml").write_text('[agent]\nrouting_mode = "economy"\n')
    Path(".deep-coder").mkdir()
    Path(".deep-coder/config.toml").write_text('[agent]\nrouting_mode = "quality"\n')
    assert Config.load().agent.routing_mode == "economy"
    monkeypatch.setenv("DEEP_CODER_MODE", "AUTO")
    assert Config.load().agent.routing_mode == "auto"
    monkeypatch.setattr("sys.argv", ["deep-coder", "--mode=quality", "--doctor"])
    banner = []
    monkeypatch.setattr(
        "deep_coder.cli.print_banner", lambda c: banner.append(c.agent.routing_mode)
    )
    with pytest.raises(SystemExit):
        main()
    assert banner == ["quality"]
    monkeypatch.setattr("sys.argv", ["deep-coder", "--mode", "unknown"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    monkeypatch.setenv("DEEP_CODER_MODE", "invalid")
    with pytest.raises(ValueError):
        Config.load()


@asynccontextmanager
async def running_ide(server):
    # Match web.run_app: TestServer forces handler_cancellation=True and can
    # cancel the disconnect cleanup before the session state has been reset.
    runner = web.AppRunner(server._app)
    await runner.setup()
    try:
        await web.TCPSite(runner, host="127.0.0.1", port=0).start()
        port = runner.addresses[0][1]
        async with ClientSession(base_url=f"http://127.0.0.1:{port}") as client:
            yield client
    finally:
        await runner.cleanup()


async def test_ws_mode_and_route_are_session_scoped():
    server = DeepCoderServer(Config())
    script = Script(one_task("task"), "ok", COMPLETE)
    server._client.collect_stream = script.collect_stream
    async with running_ide(server) as client:
        async with client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "command", "command": "/mode economy"})
            assert (await ws.receive_json(timeout=2))["mode"] == "economy"
            await ws.send_json({"type": "command", "command": "/mode typo"})
            assert (await ws.receive_json(timeout=2))["type"] == "error"
            await ws.send_json({"type": "chat", "message": "检查登录"})
            plan = await ws.receive_json(timeout=2)
            assert "economy" in plan["route"]
            await ws.send_json(
                {"type": "plan_approval_response", "id": plan["id"], "decision": "yes"}
            )
            event = await ws.receive_json(timeout=2)
            while event["type"] not in ("cost", "error", "done"):
                event = await ws.receive_json(timeout=2)
            assert "Flash 复核" in event["route"]
            assert (await ws.receive_json(timeout=2))["type"] == "done"
            await ws.send_json({"type": "command", "command": "/model"})
            assert "Flash 复核" in (await ws.receive_json(timeout=2))["content"]
        async with client.ws_connect("/ws") as second:
            await second.send_json({"type": "command", "command": "/mode"})
            assert (await second.receive_json(timeout=2))["mode"] == "auto"
            await second.send_json({"type": "command", "command": "/model"})
            assert "上次任务" not in (await second.receive_json(timeout=2))["content"]
    assert server.config.agent.routing_mode == "auto"
    assert all(role == FLASH for role, _ in script.log)


async def test_budget_reached_before_upgrade_blocks_the_pro_retry():
    from deep_coder.client import UsageStats

    o = build(one_task("task"), RuntimeError("interrupted"))
    o.tool_registry.usage = UsageStats(budget_cny=0.01, flash_cost=0.01)
    with pytest.raises(RuntimeError, match="预算"):
        await o.process("修复样例")
    assert roles(o) == [FLASH, FLASH]
    assert "Pro" not in o.route_summary()


async def test_sensitive_work_keeps_stronger_review_after_feedback():
    o = build(one_task("initial"), one_task("revised"), EDIT, "done", COMPLETE)
    o.set_approve_handler(AsyncMock(return_value=True))
    o.set_plan_approval_handler(AsyncMock(side_effect=["先看这个文件", "yes"]))
    await o.process("更新登录逻辑")
    assert roles(o) == [PRO, PRO, FLASH, FLASH, PRO]
    assert o.last_status == "complete"


async def test_disabled_verification_command_cannot_be_skipped():
    o = build(EDIT, "done")
    o.config.shell_allowed = False
    o.config.agent.verify_command = "exit 0"
    o.set_approve_handler(AsyncMock(return_value=True))
    await o.process(CHANGE)
    assert o.last_status != "complete" and "Shell 已禁用" in o.conversation[-1]["content"]
    assert roles(o) == [FLASH, FLASH]


def test_recent_skill_has_its_own_route():
    o = build()
    assert o.route_skill("/explain", "value = 1") == FLASH
    assert "/explain" in o.route_summary()
    assert o.route_skill("/review", "value = 1") == PRO
    assert "/review" in o.route_summary() and "/explain" not in o.route_summary()


def test_benchmark_completed_cost_includes_failed_and_unreported_work():
    from benchmarks.compare import summarize

    rows = [
        dict(
            variant="auto",
            cost_cny=0.01,
            seconds=1,
            passed=passed,
            reported=reported,
            false_complete=reported and not passed,
            requests=1,
            error=None,
        )
        for passed, reported in [(True, True), (True, False), (False, True)]
    ]
    summary = summarize(rows)
    assert set(summary) == {"auto"}
    assert summary["auto"]["passed"] == 2
    assert summary["auto"]["completed"] == 1
    assert summary["auto"]["false_complete"] == 1
    assert summary["auto"]["cny_per_completed"] == pytest.approx(0.03)
    assert summarize(rows[1:])["auto"]["cny_per_completed"] is None
