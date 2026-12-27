"""Replay the cross-file acceptance failures without calling a model."""

import json
from pathlib import Path

import pytest

from deep_coder.agent.acceptance import _targets
from deep_coder.agent.task import Task
from deep_coder.reporting import metrics
from tests.test_agent_integration import COMPLETE, call
from tests.test_overlap import FILES, PROMPT, both, edit, request
from tests.test_task_runs import agent, durable


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, (src, _) in FILES.items():
        Path(name).write_text(src + "\n")


@pytest.mark.parametrize(
    "description",
    [
        "修改 keys.ts 和 route.ts，display.ts 保持不变",
        "修改 keys.ts 和 route.ts，保持 display.ts 不变",
        "修改 keys.ts 和 route.ts，`display.ts` 仅供参考",
        "修改 keys.ts 和 route.ts、display.ts（无需修改）",
        "修改 keys.ts 和 route.ts，display.ts 不需要改动",
        "修改 keys.ts 和 route.ts，display.ts 不动",
        "修改 keys.ts 和 route.ts，display.ts 和 view.ts 均保持原样",
        "修改 keys.ts 和 route.ts，display.ts 和 view.ts 保持不变",
        "修改 keys.ts 和 route.ts，保持 display.ts 和 view.ts 不变",
        "修改 keys.ts、route.ts，不需要修改 display.ts",
        "修改 keys.ts，route.ts 和 display.ts（仅供参考）",
        "修改 keys.ts 和 route.ts，不修改 display.ts",
        "修改 keys.ts 和 route.ts，参考 display.ts",
        "Edit keys.ts and route.ts, display.ts is read-only",
        "Edit keys.ts and route.ts, display.ts for reference only",
        "Edit keys.ts and route.ts, leave display.ts unchanged",
    ],
)
async def test_same_rename_with_reference_qualifiers(description):
    assert _targets(description) == ({Path("keys.ts"), Path("route.ts")}, True)
    o = agent(request(edit("one", description)), *both(), "已修改", COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "complete" and len(o.client.log) == 5
    assert not o.last_followups and not o.last_rounds[0]["file_issue"]


@pytest.mark.parametrize(
    "text",
    [
        "修改 keys.ts 和 route.ts，display.ts",
        "修改 keys.ts、route.ts 和 display.ts，保持接口不变",
        "修改 keys.ts 和 route.ts，display.ts 的接口保持不变",
        "修改 keys.ts 和 route.ts，display.ts 保持不变的部分无需处理",
        "Edit keys.ts, route.ts and display.ts, keep the public API unchanged",
    ],
)
async def test_reference_detection_does_not_drop_required_files(text):
    o = agent(request(edit("one", text)), *both(), "已修改", COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "missing_target"
    assert o.last_rounds[0]["file_issue"] == "missing_target"


@pytest.mark.parametrize("on_plan", [False, True])
async def test_changed_reference_cannot_pass(on_plan):
    desc = "修改 keys.ts 和 route.ts，display.ts 保持不变"
    o = agent(
        request(edit("one", desc if on_plan else "修改 keys.ts 和 route.ts")),
        *both(),
        call("write_file", file_path="display.ts", content="unexpected"),
        "已修改",
        COMPLETE,
    )
    await o.process(PROMPT if on_plan else desc)
    assert o.last_status == "unverified" and o.last_failure_code == "protected_target"


def more(tool="read_file"):
    return json.dumps(
        {
            "status": "continue",
            "reason_code": "evidence",
            "reason": "检查剩余缺口",
            "plan": "检查",
            "tasks": [
                {"id": "t", "description": "核对修改", "tools_needed": [tool]},
            ],
        }
    )


def missing(name="private.ts"):
    return call("read_file", file_path=name)


async def test_first_file_error_and_later_tool_failure_are_separate():
    o = durable(
        request(edit("one", "修改 keys.ts 和 route.ts、display.ts")),
        *both(),
        "已修改",
        more(),
        missing(),
        missing(),
        more(),
    )
    await o.process(PROMPT)
    assert o.last_status == "unverified" and len(o.client.log) == 8
    assert o.last_failure_code == "repeated_tool_error"
    assert o.last_followups[-1]["decision"] == "no_progress"
    assert o._on_plan_approval.await_count == 2 and "重试" not in o.route_summary()
    first, second = o.last_rounds
    assert first["file_issue"] == first["failure_code"] == "missing_target"
    assert second["file_issue"] == "missing_target"
    assert second["tool_errors"] == {"not_found": 2}
    assert second["failure_code"] == "repeated_tool_error"
    assert second["unresolved_tool_errors"] == 1
    assert "private" not in json.dumps(o.last_rounds)
    run = o.checkpoints.load("")
    assert run.previous[0].diagnostics == first and run.plan.diagnostics == second
    stats = metrics(
        [dict(passed=False, reported=False, cost_cny=0, seconds=1, rounds=o.last_rounds)]
    )
    assert stats["file_issues"] == {"missing_target": 2}
    assert stats["tool_errors"] == {"not_found": 2}
    assert stats["repeated_tool_stops"] == 1


async def test_repeated_failure_with_different_paths_is_bounded():
    o = agent(*(missing(f"private-{i}.ts") for i in range(30)))
    task = Task("x", "核对调用方")
    await o.worker.execute(task)
    assert task.failure_code == "repeated_tool_error" and len(o.client.log) == 3
    assert task.tool_error_counts == {"not_found": 3}


async def test_corrected_edit_and_recovered_diagnostics_survive_restore():
    wrong = call("edit_file", file_path="keys.ts", old_string="not present", new_string="x")
    correct = call(
        "edit_file",
        file_path="keys.ts",
        old_string=FILES["keys.ts"][0],
        new_string=FILES["keys.ts"][1],
    )
    o = durable(
        request(edit("one", "修改 keys.ts 和 route.ts，display.ts 保持原样")),
        wrong,
        call("read_file", file_path="keys.ts"),
        correct,
        both()[1],
        "已修改",
        COMPLETE,
    )
    await o.process(PROMPT)
    assert o.last_status == "complete"
    assert o.last_rounds[0]["tool_errors"] == {"edit_mismatch": 1}
    assert o.last_rounds[0]["unresolved_tool_errors"] == 0
    restored = durable()
    await restored.workspace_command("/restore", "")
    assert restored.last_rounds == o.last_rounds and not restored.client.log


async def test_first_round_read_failure_can_be_fixed_by_new_action():
    o = agent(
        request(dict(id="find", description="定位源文件", tools_needed=["read_file"])),
        missing(),
        missing(),
        more("edit_file"),
        *both(),
        "已修改",
        COMPLETE,
    )
    await o.process(PROMPT)
    assert o.last_status == "complete" and o.last_failure_code is None
    assert o.last_rounds[0]["failure_code"] == "repeated_tool_error"
    assert o.last_rounds[1]["failure_code"] is None
    assert o._on_plan_approval.await_count == 2


async def test_unavailable_tool_is_not_a_new_action():
    o = agent(
        request(dict(id="find", description="定位源文件", tools_needed=["read_file"])),
        missing(),
        missing(),
        more("exec_shell"),
    )
    o.config.shell_allowed = False
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "repeated_tool_error"
    assert o._on_plan_approval.await_count == 1 and len(o.client.log) == 4


async def test_plan_local_read_only_reference_does_not_block_other_worker():
    o = agent(
        request(
            edit("first", "修改 keys.ts，route.ts 保持不变"),
            edit("second", "修改 route.ts，keys.ts 保持不变", "first"),
        ),
        both()[0],
        "已修改",
        both()[1],
        "已修改",
        COMPLETE,
    )
    await o.process(PROMPT)
    assert o.last_status == "complete"


async def test_repeated_read_among_failures_does_not_mask_stall():
    batch = {
        "tool_calls": [
            missing("private.ts")["tool_calls"][0],
            dict(missing("keys.ts")["tool_calls"][0], id="2"),
        ]
    }
    o = agent(batch, batch, batch)
    task = Task("x", "核对调用方")
    await o.worker.execute(task)
    assert task.failure_code == "repeated_tool_error" and len(o.client.log) == 3


async def test_corrected_edit_in_same_response_prevents_an_early_stop():
    wrong = call("edit_file", file_path="keys.ts", old_string="nope", new_string="x")
    correct = call(
        "edit_file",
        file_path="keys.ts",
        old_string=FILES["keys.ts"][0],
        new_string=FILES["keys.ts"][1],
    )
    batch = {"tool_calls": [wrong["tool_calls"][0], dict(correct["tool_calls"][0], id="2")]}
    o = agent(
        request(edit("one", "修改 keys.ts 和 route.ts")), wrong, batch, both()[1], "ok", COMPLETE
    )
    await o.process(PROMPT)
    assert o.last_status == "complete"
    assert o.last_rounds[0]["tool_errors"] == {"edit_mismatch": 2}
    assert o.last_rounds[0]["unresolved_tool_errors"] == 0
    assert o._on_approve.await_count == 4


@pytest.mark.parametrize(
    "field", ["file_issue", "failure_code", "tool_errors", "edit_gap", "other"]
)
async def test_untrusted_checkpoint_cannot_export_labels(field):
    o = durable(request(edit("one", "修改 keys.ts 和 route.ts")), *both(), "ok", COMPLETE)
    await o.process(PROMPT)
    path = o.checkpoints._path(o.last_run_id)
    raw = json.loads(path.read_text())
    raw["run"]["plan"]["diagnostics"][field] = (
        {"private": 3} if field == "tool_errors" else "private"
    )
    path.write_text(json.dumps(raw))
    restored = durable()
    with pytest.raises(ValueError):
        await restored.workspace_command("/restore", "")
    assert not restored.last_rounds and not restored.client.log


async def test_legacy_round_summary_restores_without_fabricating_labels():
    o = durable(request(edit("one", "修改 keys.ts 和 route.ts")), *both(), "ok", COMPLETE)
    await o.process(PROMPT)
    path = o.checkpoints._path(o.last_run_id)
    raw = json.loads(path.read_text())
    plan = raw["run"]["plan"]
    del plan["tasks"][0]["tool_error_counts"]
    for field in ("tool_errors", "file_issue", "failure_code"):
        del plan["diagnostics"][field]
    path.write_text(json.dumps(raw))
    restored = durable()
    await restored.workspace_command("/restore", "")
    assert restored.loaded_complete and restored.last_rounds == [plan["diagnostics"]]
    stats = metrics(
        [dict(passed=True, reported=True, cost_cny=0, seconds=1, rounds=restored.last_rounds)]
    )
    assert "tool_errors" not in stats and "file_issues" not in stats


@pytest.mark.parametrize(
    "bad, category",
    [
        (missing("../outside.ts"), "path_rejected"),
        (call("read_file"), "invalid_arguments"),
        (call("private_fake_tool"), "unknown_tool"),
        (missing("."), "wrong_file_type"),
        (call("edit_file", file_path="keys.ts", old_string="s", new_string="x"), "edit_ambiguous"),
    ],
)
async def test_errors_export_only_fixed_categories(bad, category):
    o = agent(request(edit("one", "修改 keys.ts")), bad, bad, COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "unverified"
    assert o.last_rounds[0]["tool_errors"] == {category: 2}
    assert o.last_rounds[0]["failure_code"] == "repeated_tool_error"
    assert "private" not in json.dumps(o.last_rounds)
