"""Budget admission, per-round review reservations and Auto routing decisions."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deep_coder.agent.checkpoints import Checkpoints
from deep_coder.agent.routing import FLASH, PRO, needs_pro_review
from deep_coder.agent.task import Plan, Task
from deep_coder.client import BudgetExceeded, DeepSeekClient, UsageStats, estimate
from deep_coder.config import Config, ModelConfig
from tests.test_agent_integration import COMPLETE, block, build, call, one_task
from tests.test_routing import MORE, roles


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))


def budget_agent(amount, *replies):
    o = build(*replies)
    o.config.agent.budget_cny = amount
    o.client.usage = o.tool_registry.usage = UsageStats(budget_cny=amount)
    return o


def test_minor_retry_and_planner_prose_do_not_escalate():
    task = Task("t", "检查代码实现", retry_count=1)
    assert not needs_pro_review(Plan("review layout", [task]))
    task.evidence.append("exec_shell git push: success=True")
    assert needs_pro_review(Plan("review layout", [task]))


async def test_repeated_followup_is_optional_and_requires_headroom():
    for amount, final_role in [(0.0, PRO), (2.0, PRO), (0.04, FLASH)]:
        o = budget_agent(amount, one_task("first"), "a", MORE, "b", MORE, "c", COMPLETE)
        await o.process("诊断样例")
        assert roles(o) == [FLASH] * 5 + [final_role] * 2
        assert o.last_status == "complete"
        assert o.client.usage.review_reserve == 0
        if final_role == FLASH:
            assert "预算有限" in o.route_summary()


async def test_failed_check_cannot_pass_when_pro_is_too_expensive():
    o = budget_agent(0.025, one_task("work"), "ok", COMPLETE)
    o.config.agent.verify_command = "exit 1"
    o.config.approval_policy = "auto"
    await o.process("诊断样例")
    assert roles(o) == [FLASH] * 3
    assert "预算有限" in o.route_summary()
    assert o.last_status != "complete"


async def test_risk_review_cannot_be_downgraded_to_fit_budget():
    o = budget_agent(0.02, one_task("sensitive"), "ok", COMPLETE)
    with pytest.raises(BudgetExceeded):
        await o.process("修复登录鉴权")
    assert roles(o) == []
    assert o.client.usage.review_reserve == 0


async def test_reserved_amount_is_available_only_to_review_and_refunded():
    o = budget_agent(1, one_task("work"), "ok", COMPLETE)
    stream = o.client.collect_stream
    reservations = []

    async def inspect(**kwargs):
        u = o.client.usage
        reservations.append(u.review_reserve)
        if len(reservations) == 2:
            with pytest.raises(BudgetExceeded):
                u.check_budget(u.remaining + 0.00001)
            u.flash_cost = u.remaining
        if len(reservations) == 3:
            assert u.remaining == pytest.approx(reservations[1])
        return await stream(**kwargs)

    o.client.collect_stream = inspect
    await o.process("诊断样例")
    assert reservations[0] == reservations[1] > 0
    assert reservations[-1] == 0
    assert "预留复核" in o.route_summary()
    assert o.last_status == "complete"
    assert o.client.usage.total_cost < 1


async def test_budget_exception_never_retries_and_checkpoint_can_resume():
    o = budget_agent(0.2, one_task("fix"), BudgetExceeded("预算不足"))
    o.checkpoints = Checkpoints(Path.cwd())
    with pytest.raises(BudgetExceeded):
        await o.process("诊断样例")
    assert roles(o) == [FLASH, FLASH]
    assert o.last_status == "budget"
    assert o.checkpoints.load("").status == "budget"
    assert o.client.usage.review_reserve == 0
    recovered = budget_agent(0.2, "verified", COMPLETE)
    recovered.checkpoints = o.checkpoints
    recovered.set_plan_approval_handler(AsyncMock(return_value="yes"))
    await recovered.workspace_command("/restore", "")
    assert recovered.last_status == "complete"
    assert roles(recovered) == [FLASH] * 2
    assert "预留复核" in recovered.route_summary()


async def test_plan_rejection_and_direct_return_release_reserve():
    o = budget_agent(0.1, one_task("read"))
    o.set_plan_approval_handler(AsyncMock(return_value="no"))
    await o.process("诊断样例")
    assert o.client.usage.remaining == 0.1
    Path("sample.py").write_text("ok")
    quick = budget_agent(0.1, call("read_file", file_path="sample.py"), "seen")
    await quick.process("查看 sample.py")
    assert roles(quick) == [FLASH, FLASH]
    assert quick.client.usage.remaining == 0.1


async def test_correction_prompt_changes_and_remains_on_flash():
    o = budget_agent(1, one_task("work"), "ok", "invalid", COMPLETE)
    await o.process("诊断样例")
    assert roles(o) == [FLASH] * 4
    assert "格式不完整" in o.client.log[-1][1][-1]["content"]
    assert o.last_status == "complete"


def test_reservations_account_for_unknown_pages_and_tool_costs():
    usage = UsageStats(budget_cny=2.0, unknown_page_files=1, web_requests=2)
    assert usage.remaining == pytest.approx(0.49)
    with usage.protect_review(0.20), usage.hold(0.25):
        assert usage.remaining == pytest.approx(0.04)
        with pytest.raises(BudgetExceeded):
            with usage.hold(0.05):
                pytest.fail("overlapping tool requests must not spend protected funds")
    assert usage.remaining == pytest.approx(0.49)
    usage.unpriced_requests = 1
    with pytest.raises(BudgetExceeded):
        usage.check_budget()


async def test_cap_uses_input_model_price_and_configured_maximum():
    usage = UsageStats(budget_cny=0.02)
    model = "deepseek-flash"
    prompt = ["x" * 999]
    with usage.protect_review(0.01):
        async with usage.completion_limit(model, prompt, 16384) as cap:
            assert 256 <= cap < 16384
            assert usage.estimated_cost(model, estimate(prompt), cap) <= 0.01 + 1e-12
            assert usage.remaining < 0.00001
        async with usage.completion_limit(model, prompt, 100) as cap:
            assert cap == 100
        with pytest.raises(BudgetExceeded):
            async with usage.completion_limit(model, "x" * 50000, 16384):
                pytest.fail()
        with pytest.raises(BudgetExceeded):
            async with usage.completion_limit("unknown", prompt, 100):
                pytest.fail()
    assert usage.remaining == 0.02
    async with UsageStats().completion_limit("unknown", prompt, 9999) as cap:
        assert cap == 9999


async def test_parallel_admission_waits_for_unused_tokens():
    usage = UsageStats(budget_cny=0.01)
    waiting = asyncio.Event()

    async def second():
        waiting.set()
        async with usage.completion_limit("deepseek-flash", [], 16000) as cap:
            return cap

    async with usage.completion_limit("deepseek-flash", [], 16000) as cap:
        job = asyncio.create_task(second())
        await waiting.wait()
        assert not job.done()
    assert await asyncio.wait_for(job, 2) == cap
    assert usage.remaining == 0.01


def chunk(content="test", finish=None):
    delta = SimpleNamespace(content=content, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)], usage=None)


async def test_cancelled_stream_releases_reservations_and_bills_partial_output():
    client = DeepSeekClient(Config(model=ModelConfig(api_key="local-only")))
    client.usage.budget_cny = 0.02
    seen = asyncio.Event()

    async def response():
        yield chunk()
        seen.set()
        await asyncio.Future()

    client._client.chat.completions.create = AsyncMock(return_value=response())
    with client.usage.protect_review(0.01):
        job = asyncio.create_task(client.collect_stream([]))
        await asyncio.wait_for(seen.wait(), 1)
        assert client.usage.remaining < 0.00001
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    assert client.usage.remaining == pytest.approx(0.02 - client.usage.total_cost)
    assert client.usage.total_cost > 0 and client.usage.estimated_requests == 1
    assert client._client.chat.completions.create.await_args.kwargs["max_tokens"] < 16384
    await client.aclose()


async def test_truncated_response_cannot_be_used_as_verdict():
    client = DeepSeekClient(Config(model=ModelConfig(api_key="local-only")))

    async def response():
        yield chunk(block({"status": "complete"}) + "\npartial", "length")

    client._client.chat.completions.create = AsyncMock(return_value=response())
    with pytest.raises(RuntimeError, match="长度限制"):
        await client.collect_stream([])
    assert client.usage.total_cost > 0
    await client.aclose()


async def test_ws_budget_stop_shows_cost_first():
    from deep_coder.server import DeepCoderServer
    from tests.test_routing import running_ide

    cfg = Config()
    cfg.agent.budget_cny = 0.00001
    server = DeepCoderServer(cfg)
    server._client.collect_stream = AsyncMock()
    async with running_ide(server) as client, client.ws_connect("/ws") as ws:
        await ws.send_json({"type": "chat", "message": "修复任务"})
        cost = await ws.receive_json(timeout=3)
        assert cost["type"] == "cost" and cost["budget"] == cfg.agent.budget_cny
        assert cost["remaining"] == cfg.agent.budget_cny
        error = await ws.receive_json(timeout=3)
        assert error["type"] == "error" and "预算" in error["message"]
        server._client.collect_stream.assert_not_called()


def test_budget_summary_keeps_estimates_separate():
    u = UsageStats(budget_cny=0.1, flash_cost=0.01)
    with u.protect_review(0.02), u.hold(0.03):
        text = u.summary()
        assert "可用 ¥0.040000" in text
        assert "复核预留 ¥0.020000" in text
        assert "在途预估 ¥0.030000" in text
        assert "会话估算 ¥0.010000" in text


async def test_exception_during_request_releases_all_reservations():
    cfg = Config(model=ModelConfig(api_key="local"))
    cfg.agent.budget_cny = 0.02
    client = DeepSeekClient(cfg)
    client._client.chat.completions.create = AsyncMock(side_effect=OSError("offline"))
    with pytest.raises(OSError):
        with client.usage.protect_review(0.01):
            await client.collect_stream([])
    assert client.usage.total_cost == 0 and client.usage.remaining == 0.02
    await client.aclose()


async def test_review_is_not_dropped_on_cancellation():
    o = budget_agent(0.2, one_task("task"), "ok", COMPLETE)
    reported = asyncio.Event()
    stream = o.client.collect_stream

    async def pause(**kwargs):
        if len(o.client.log) == 1:
            reported.set()
            await asyncio.Future()
        return await stream(**kwargs)

    o.client.collect_stream = pause
    job = asyncio.create_task(o.process("诊断项目"))
    await asyncio.wait_for(reported.wait(), 2)
    assert o.client.usage.review_reserve > 0
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert o.client.usage.review_reserve == 0 and o.last_status != "complete"


async def test_budget_clipped_response_keeps_last_usage_and_stops_retry():
    cfg = Config(model=ModelConfig(api_key="local"))
    cfg.agent.budget_cny = 0.02
    client = DeepSeekClient(cfg)

    async def response():
        yield chunk(block({"status": "complete"}) + "\npartial", "length")
        yield SimpleNamespace(
            choices=[],
            usage=SimpleNamespace(
                prompt_tokens=110, completion_tokens=400, prompt_cache_hit_tokens=30
            ),
        )

    create = AsyncMock(return_value=response())
    client._client.chat.completions.create = create
    with pytest.raises(BudgetExceeded, match="截断"):
        await client.collect_stream([])
    assert client.usage.total_completion_tokens == 400
    assert client.usage.cached_tokens == 30
    assert client.usage.remaining == pytest.approx(0.02 - client.usage.total_cost)
    create.assert_awaited_once()
    await client.aclose()
