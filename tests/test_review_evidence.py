"""Review the latest real files, including after extra work and checkpoint recovery."""

import json
from pathlib import Path

import pytest

from deep_coder.agent.acceptance import new_action, round_progress
from deep_coder.agent.evidence import compact_patch, review_changes
from deep_coder.agent.task import Plan, Task
from deep_coder.client import BudgetExceeded
from deep_coder.reporting import metrics
from deep_coder.tools.base import FileSnapshot
from tests.test_agent_integration import COMPLETE, call
from tests.test_task_runs import FIXED, ORIGINAL, PLAN, REQUEST, agent, durable, write


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    Path("sample.py").write_text(ORIGINAL)


def more(tool="read_file", code="evidence", reason="确认操作符"):
    return json.dumps(
        {
            "status": "continue",
            "reason_code": code,
            "reason": reason,
            "plan": "检查结果",
            "tasks": [
                {
                    "id": "next",
                    "description": "读取 sample.py" if tool == "read_file" else "修改 sample.py",
                    "tools_needed": [tool],
                }
            ],
        }
    )


READ = call("read_file", file_path="sample.py")


def reviews(o):
    return [
        messages[-1]["content"]
        for _, messages in o.client.log
        if "Runtime evidence:" in (messages[-1]["content"] or "")
    ]


def test_compaction_keeps_distant_edits_and_logic():
    patch = "\n".join(
        ["@@ -1 +1,501 @@", "-before", "+first"]
        + [f"+value = {i}" for i in range(400)]
        + ["+    if color[dep] == 1:", "+        raise ValueError()"]
        + [f"+next_value = {i}" for i in range(100)]
        + ["+last", "@@ -950 +1452 @@", "-old", "+new"]
    )
    assert compact_patch(patch, len(patch)) == patch
    view = compact_patch(patch, 700)
    assert len(view) <= 700 and "已压缩" in view and "\n…\n" in view
    assert all(x in view for x in ("-before", "if color", "raise", "+last", "@@ -950", "+new"))
    giant = "@@ -1 +1 @@\n+" + "x" * 40000 + "END"
    assert "END" in compact_patch(giant, 500)
    for n in (0, 1, 30, 159, 160, 350, 500):
        assert len(compact_patch(patch, n)) <= n


def test_multi_file_review_redistributes_unused_space(tmp_path):
    def snapshot(path, old, new):
        return FileSnapshot(str(tmp_path / path), old, old is not None, new, True)

    large = snapshot("large.py", None, "x\n" * 2000)
    assert len(review_changes(tmp_path, (large,))) <= 6000
    small = snapshot("zero", "", None)
    view = review_changes(tmp_path, (large, small))
    assert "已压缩" not in view and "[新增] large.py" in view and "[删除] zero" in view
    assert str(tmp_path) not in view and 6000 < len(view) <= 7400
    many = tuple(snapshot(f"{i}.txt", "a", "b" * 1000) for i in range(38))
    view = review_changes(tmp_path, many, "请修改 9.txt")
    assert "[修改] 9.txt" in view
    assert "另有 6 个文件" in view and len(view) <= 10000


async def test_late_branch_is_visible_once_in_each_review_and_not_in_summary():
    content = "# context\n" * 220 + "if color[dep] == 1:\n    raise ValueError()\n"
    o = durable(PLAN, write(content), "done", more(), READ, "ok", COMPLETE)
    await o.process(REQUEST)
    assert o.last_status == "complete" and len(reviews(o)) == 2
    for prompt in reviews(o):
        assert prompt.count("+if color[dep] == 1:") == 1
        assert prompt.count("[修改] sample.py") == 1
    assert "确认操作符" in reviews(o)[1]
    record = o.checkpoints.load("")
    assert not any("color[" in text for text in record.summaries)
    assert record.previous[0].snapshot_end == record.plan.snapshot_end == 1
    assert len(record.followups) == 1 and record.followups[0].decision == "scheduled"
    restored = durable()
    await restored.workspace_command("/restore", "")
    assert restored.last_followups == o.last_followups and not restored.client.log


async def test_same_path_new_edit_supersedes_old_patch():
    o = agent(PLAN, write("temporary\n"), "done", more("edit_file"), write(), "ok", COMPLETE)
    await o.process(REQUEST)
    first, second = reviews(o)
    assert "+temporary" in first and "+temporary" not in second
    assert "-" + ORIGINAL in second and "+" + FIXED in second
    assert o.last_status == "complete"


@pytest.mark.parametrize("actions", [[READ], [write()], [write("tmp"), write()]])
async def test_repeated_rejection_stops_before_escalation_or_approval(actions):
    followup = more("read_file" if actions == [READ] else "edit_file")
    o = agent(PLAN, write(), "done", followup, *actions, "ok", more())
    await o.process(REQUEST)
    assert o.last_status == "unverified" and "无新增进展" in o.conversation[-1]["content"]
    assert o._on_plan_approval.await_count == 2 and len(reviews(o)) == 2
    assert not any("升级 Pro" in entry for entry in o.route_log)
    assert [x["progress"] for x in o.last_followups] == ["changed", "unchanged"]
    assert o.last_followups[-1]["decision"] == "no_progress"
    assert Path("sample.py").read_text() == FIXED
    row = dict(passed=True, reported=False, seconds=1, cost_cny=0)
    assert metrics([row])["no_progress_stops"] is None
    data = metrics([dict(row, followups=o.last_followups)])
    assert data["followup_reasons"] == {"evidence": 2} and data["no_progress_stops"] == 1


async def test_read_only_followup_rejects_rewrite_before_dispatch():
    o = agent(PLAN, write(), "done", more(), write("unexpected"))
    await o.process(REQUEST)
    assert o.last_denied and o.last_status == "unverified"
    assert o.last_task_outcomes[-1]["write_attempts"] == 0
    assert Path("sample.py").read_text() == FIXED


async def test_new_action_after_inspection_still_needs_approval():
    o = agent(
        PLAN,
        write("partial"),
        "done",
        more(),
        READ,
        "ok",
        more("edit_file", "incorrect_change"),
        write(),
        "fixed",
        COMPLETE,
    )
    await o.process(REQUEST)
    assert o._on_plan_approval.await_count == 3 and o.last_status == "complete"
    assert o.last_followups[-1]["decision"] == "scheduled"


async def test_resume_interrupted_second_review_uses_saved_round_boundary():
    o = durable(PLAN, write(), "done", more(), READ, "ok", BudgetExceeded("pause"))
    with pytest.raises(BudgetExceeded):
        await o.process(REQUEST)
    restored = durable(more())
    await restored.workspace_command("/restore", "")
    assert len(restored.client.log) == 1 and "+" + FIXED in reviews(restored)[0]
    assert [x["decision"] for x in restored.last_followups] == ["scheduled", "no_progress"]
    assert restored.last_status == "unverified"


async def test_legacy_checkpoint_keeps_valid_changes_and_discards_old_preview():
    o = durable(PLAN, write(), "done", more(), READ, "ok", RuntimeError("offline"))
    with pytest.raises(RuntimeError):
        await o.process(REQUEST)
    path = o.checkpoints._path(o.last_run_id)
    raw = json.loads(path.read_text())
    run = raw["run"]
    del run["followups"]
    for plan in [*run["previous"], run["plan"]]:
        del plan["snapshot_end"], plan["check_passed"]
        plan["tasks"][0]["evidence"].append("@@ -1 +1 @@\n+stale")
    path.write_text(json.dumps(raw))
    restored = durable(COMPLETE)
    await restored.workspace_command("/restore", "")
    assert restored.last_status == "complete" and not restored.last_followups
    assert "+stale" not in reviews(restored)[0] and "+" + FIXED in reviews(restored)[0]


async def test_unknown_model_label_and_local_reason_cannot_forge_evidence():
    o = durable(PLAN, "ok", more(code="private path", reason="key=secret " + "a" * 600))
    o.config.model.api_key = "secret"
    o._on_plan_approval.side_effect = ["yes", "no"]
    await o.process(REQUEST)
    item = o.checkpoints.load("").followups[0]
    assert len(item.reason) <= 500 and "secret" not in item.reason
    assert item.public() == dict(
        round=1,
        reason_code="other",
        runtime_issue="no_write",
        progress="unchanged",
        task_count=1,
        decision="rejected",
    )


def test_check_transition_and_new_action_require_new_evidence():
    plan = Plan.from_dict(dict(plan="ok", tasks=[], snapshot_end=8, check_passed=True))
    assert plan.check_passed is None and round_progress(plan, [], True) == "unknown"
    plan.snapshot_end = 0
    plan.check_passed = False
    assert round_progress(plan, [], True) == "check_passed"
    plan.check_passed = True
    assert round_progress(plan, [], True) == "unchanged"
    read = Plan("inspect", [Task("r", "复核修改", ["read_file"])])
    assert not new_action(read, read)
    assert new_action(read, Plan("check", [Task("c", "test", ["exec_shell"])]))
    assert new_action(read, Plan("fix", [Task("e", "修改 sample.py")]))


def test_large_number_of_hunks_cannot_crowd_out_code():
    lines = []
    for i in range(1, 901):
        lines += [f"@@ -{i} +{i} @@", "-before", "+if failed:" if i == 786 else "+after"]
    view = compact_patch("\n".join(lines), 650)
    assert len(view) <= 650
    assert "@@ -786 +786 @@" in view and "+if failed:" in view
    assert "@@ -1 +1 @@" in view and "@@ -900 +900 @@" in view


def test_scope_cannot_offer_a_shell_command_to_avoid_early_stop():
    current = Plan("inspect", [Task("a", "读取 sample.py", ["read_file"])])
    command = Task("b", "run tests", ["exec_shell"], allowed_tools=frozenset({"read_file"}))
    assert not new_action(current, Plan("check", [command]))


async def test_newly_passing_check_is_progress_but_cannot_force_completion():
    from unittest.mock import AsyncMock

    o = agent(PLAN, write(), "done", more(), READ, "ok", more(), READ, "ok", more())
    o.config.agent.verify_command = "check"
    o.check_workspace = AsyncMock(side_effect=[(False, "failed"), (True, "ok"), (True, "ok")])
    await o.process(REQUEST)
    assert len(reviews(o)) == 3
    assert o.last_followups[0]["runtime_issue"] == "check_failed"
    assert o.last_followups[1]["progress"] == "check_passed"
    assert o.last_followups[-1]["decision"] == "round_limit"
    assert o.last_status == "unverified"


async def test_modified_checkpoint_cannot_export_arbitrary_labels():
    o = durable(PLAN, write(), "done", more(), READ, "ok", COMPLETE)
    await o.process(REQUEST)
    path = o.checkpoints._path(o.last_run_id)
    data = json.loads(path.read_text())
    data["run"]["followups"][0]["reason_code"] = "arbitrary text"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        o.checkpoints.load("")


async def test_different_targets_across_rounds_share_one_verified_diff():
    o = agent(
        PLAN,
        write(),
        "fixed",
        more("edit_file"),
        write("added\n", "extra.py"),
        "added",
        COMPLETE,
    )
    await o.process("修改 sample.py 和 extra.py 中的实现并保存")
    first, second = reviews(o)
    assert "[新增] extra.py" not in first
    assert second.count("[修改] sample.py") == second.count("[新增] extra.py") == 1
    assert "+" + FIXED in second and "+added" in second
    assert o.last_status == "complete"
