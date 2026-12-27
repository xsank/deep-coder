"""Checks at the planner / worker / reviewer boundaries, with no API access."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deep_coder.agent.prompt_context import edit_read, planning_history
from deep_coder.agent.task import Task
from deep_coder.reporting import metrics
from deep_coder.tools.file_ops import EditFileTool, MultiEditFileTool
from tests.test_agent_integration import block, build, call, one_task

REQUEST = "把 sample.py 中的 value 改为 2"
EDIT = call("edit_file", file_path="sample.py", old_string="value = 1", new_string="value = 2")
DONE = '{"status":"complete","report":"已保存。"}'


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    Path("sample.py").write_text("value = 1\n")


async def test_preview_and_single_object_review_keep_approval_and_evidence():
    agent = build(EDIT, "worker-summary", DONE)
    approve = AsyncMock(return_value=True)
    agent.set_approve_handler(approve)
    await agent.process(REQUEST)
    assert agent.last_status == "complete" and agent.last_review_repairs == 0
    assert len(agent.client.log) == 3
    initial = agent.client.log[0][1]
    assert "value = 1" in initial[0]["content"]
    assert sum(m["content"].count(REQUEST) for m in initial) == 1
    approve.assert_awaited_once()
    assert approve.await_args.args[0] == "edit_file"
    review = agent.client.log[-1][1][-1]["content"]
    assert review.count("worker-summary") == 1
    assert "Net file changes" in review and "+value = 2" in review
    assert agent.conversation[-1]["content"] == "已保存。"


@pytest.mark.parametrize(
    "policy", ["always", "none", "manual-read", "hidden", "explicit", "auto-no-preview"]
)
async def test_no_implicit_preview_when_read_unavailable_or_selection_present(policy):
    agent = build(EDIT)
    if policy == "auto-no-preview":
        agent.config.approval_policy = "auto"
        agent.config.agent.auto_approve_reads = False
        assert not agent.worker.can_preview(Task("t", REQUEST, requires_change=True))
        return
    if policy == "manual-read":
        agent.config.agent.auto_approve_reads = False
    elif policy == "hidden":
        agent.tool_registry.hidden_tools.add("read_file")
    elif policy == "explicit":
        Path("sample.py").write_text("value = 1\nselected = True")
        agent.repo.command("add sample.py:2")
    else:
        agent.config.approval_policy = policy
    agent.set_approve_handler(AsyncMock(return_value=False))
    await agent.process(REQUEST)
    assert agent.last_denied and len(agent.client.log) == 1
    prompt = agent.client.log[0][1][0]["content"]
    assert "value = 1" not in prompt
    if policy == "explicit":
        assert prompt.count("selected = True") == 1
    assert Path("sample.py").read_text().startswith("value = 1")


async def test_planned_edit_preview_only_user_named_target_and_after_plan_approval():
    plan = block({"plan": "更新", "tasks": [{"id": "a", "description": "修改 sample.py"}]})
    agent = build(plan, EDIT, "done", DONE)
    agent.set_approve_handler(AsyncMock(return_value=True))
    agent.set_plan_approval_handler(AsyncMock(return_value="yes"))
    await agent.process("请修复 sample.py 里的错误并保存。")
    assert "value = 1" not in agent.client.log[0][1][0]["content"]
    assert "value = 1" in agent.client.log[1][1][0]["content"]
    assert agent.last_status == "complete"
    agent._request = "请修复 another.py"
    task = Task("a", "修改 sample.py", requires_change=True)
    assert not await agent._worker_context(task, "")
    agent._request = REQUEST
    task.allowed_tools = frozenset({"edit_file"})
    assert not await agent._worker_context(task, "")


async def test_long_read_window_duplicate_and_explicit_range():
    source = "# filler line\n" * 720 + "def locateTarget(): return 42\n" + "# tail\n" * 700
    Path("big.py").write_text(source)
    read = call("read_file", file_path="big.py")
    full = call("read_file", file_path="big.py", offset=0, limit=1421)
    agent = build(read, read, full, "out")
    await agent.worker.execute(Task("a", "修改 locateTarget", requires_change=True))
    first = agent.client.log[1][1][-1]["content"]
    assert "721\tdef locateTarget" in first and "已压缩" in first and len(first) <= 8000
    second = agent.client.log[2][1]
    assert "重复读取" in second[-3]["content"] and second[-1]["content"] == first
    latest = agent.client.log[3][1][-1]["content"]
    assert len(latest) > 8000 and "已压缩" not in latest
    assert edit_read("1\tdef foo()", "foo") == "1\tdef foo()"


def test_history_retains_constraints_and_last_turn_without_mutating():
    history = [
        {"role": "user", "content": "do not touch tests" * 400},
        {"role": "assistant", "content": "start" + "a" * 6000 + "end", "reasoning_content": "x"},
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": "b" * 3000},
        {"role": "user", "content": "continue"},
    ]
    view = planning_history(history)
    assert view[0] == history[0] and view[-2:] == history[-2:]
    assert len(view[1]["content"]) == 1200 and view[1]["content"].endswith("end")
    assert "reasoning_content" not in view[1] and history[1]["reasoning_content"] == "x"
    assert len(history[1]["content"]) > 6000


async def test_exact_match_hint_does_not_apply_or_reveal_code():
    source = "private = 'x'\nvalue = 1\nvalue = 1\n"
    Path("sample.py").write_text(source)
    tool = EditFileTool()
    multi = MultiEditFileTool()
    for old in ["    value = 1", "value = 1", ""]:
        edit = {"old_string": old, "new_string": "value = 2"}
        for result in [
            await tool.execute("sample.py", **edit),
            await multi.execute("sample.py", [edit]),
        ]:
            assert not result.success and "private" not in result.content
            if old:
                assert "L2, L3" in result.content and "offset=0" in result.content
    assert Path("sample.py").read_text() == source


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "[]",
        "null",
        '{"status":"complete"}',
        '{"status":"complete","report":"   "}',
        '{"status":"complete","report":true}',
        '{"status":"continue","status":"complete","report":"ok"}',
        '{"status":"complete","report":"ok","tasks":[]}',
        DONE + " trailing",
        '{"status":"continue","reason":"r","plan":"more","tasks":[]}',
        '{"status":"continue","reason":"r","plan":"more","tasks":[{"id":"t",'
        '"description":"work","depends_on":["t"]}]}',
    ],
)
def test_invalid_or_ambiguous_review_fails_closed(bad):
    assert build()._parse_verdict(bad)[0] == "unverified"


async def test_structured_replan_checks_dag_scope_and_approval():
    more = json.dumps(
        {
            "status": "continue",
            "reason": "missing",
            "plan": "update",
            "tasks": [
                {
                    "id": "fix",
                    "description": "修改 sample.py",
                    "allowed_tools": ["exec_shell"],
                    "status": "completed",
                    "changed_files": ["sample.py"],
                }
            ],
        }
    )
    agent = build(one_task("a"), "analysis", more, EDIT, "changed", DONE)
    agent.set_plan_approval_handler(AsyncMock(return_value="yes"))
    agent.set_approve_handler(AsyncMock(return_value=True))
    await agent.process("请修复 sample.py")
    assert agent.last_status == "complete" and len(agent.last_rounds) == 2
    assert agent._on_plan_approval.await_count == 2 and agent._on_approve.await_count == 1
    assert "analysis" in agent.client.log[-1][1][-1]["content"]
    assert agent.last_review_repairs == 0


async def test_structured_report_with_code_and_missing_change():
    report = "示例\n```json\n{}\n```"
    agent = build(one_task("a"), "done", DONE)
    for encode in (block, json.dumps):
        data = encode({"status": "complete", "report": report})
        assert agent._parse_verdict(data) == ("complete", "", report)
    await agent.process("请修改 sample.py")
    assert agent.last_status != "complete"
    assert "未通过验收" in agent.conversation[-1]["content"]


async def test_empty_json_output_has_only_one_repair():
    agent = build(one_task("a"), "result", "  ", " ")
    await agent.process("诊断样例")
    assert agent.last_review_repairs == 1 and len(agent.client.log) == 4
    assert agent.last_status != "complete"


def test_first_round_metric_requires_graded_delivery_and_net_change():
    row = dict(passed=True, reported=True, cost_cny=None, seconds=1)
    assert metrics([row])["first_round_completion_rate"] is None
    row.update(rounds=[{"net_files": 1}], review_repairs=0)
    data = metrics(
        [
            row,
            dict(row, passed=False),
            dict(row, reported=False),
            dict(row, rounds=[{"net_files": 0}]),
            dict(row, rounds=row["rounds"] * 2, review_repairs=1),
        ]
    )
    assert data["first_round_completed"] == data["review_repairs"] == 1
    assert data["first_round_completion_rate"] == 0.2


@pytest.mark.parametrize("success", [True, False])
async def test_compact_old_source_only_after_success_and_keep_originals(success):
    before = ("# 保留\n" * 130) + "old_name = 1\n" + ("# 尾部\n" * 120)
    after = before.replace("old_name = 1", "new_name = 3")
    if success:
        Path("sample.py").write_text(before)
    instruction = call("edit_file", file_path="sample.py", old_string=before, new_string=after)
    instruction["reasoning_content"] = "trace"
    raw = instruction["tool_calls"][0]["function"]["arguments"]
    agent = build(instruction, "summary", DONE)
    approve = AsyncMock(return_value=True)
    agent.set_approve_handler(approve)
    await agent.process(REQUEST)
    assistant, tool = agent.client.log[1][1][-2:]
    assert assistant["reasoning_content"] == "trace"
    history = assistant["tool_calls"][0]
    assert history["id"] == tool["tool_call_id"]
    assert instruction["tool_calls"][0]["function"]["arguments"] == raw
    assert json.loads(approve.await_args.args[1])["old_string"] == before
    projected = json.loads(history["function"]["arguments"])
    assert projected["new_string"] == after
    if success:
        assert len(projected["old_string"]) < len(before) // 2
        assert "old_name = 1" in projected["old_string"] and "省略" in projected["old_string"]
        assert Path("sample.py").read_text() == after
        snap = agent.tool_registry.snapshots.since(0)[0]
        assert snap.original_content == before and snap.expected == after
        review = agent.client.log[-1][1][-1]["content"]
        assert "-old_name = 1" in review and "+new_name = 3" in review
    else:
        assert projected["old_string"] == before
        assert not agent.tool_registry.snapshots.since(0)


def test_dependency_summary_preserves_end_and_groups_identical_output():
    from deep_coder.agent.prompt_context import dependency_summary

    paragraph = "header" + "x" * 4200 + "footer"
    summary = dependency_summary([("one", paragraph), ("two", paragraph), ("three", "third")])
    assert len(summary) < 2000 and summary.count("header") == summary.count("footer") == 1
    assert "one, two" in summary and "third" in summary
