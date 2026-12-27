"""An approved predecessor can supply evidence, never permission or a verdict."""

import json
from pathlib import Path

import pytest

from benchmarks import locate
from deep_coder.agent.acceptance import merge_duplicate_edits
from deep_coder.agent.task import Plan
from deep_coder.reporting import metrics
from tests.test_agent_integration import COMPLETE, block, call
from tests.test_task_runs import agent, durable, write


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, (src, _) in locate.CASES["typescript"][1].items():
        Path(name).write_text(src + "\n")


def edit(name, description, *deps, **extra):
    return dict(
        id=name,
        description=description,
        depends_on=list(deps),
        tools_needed=["read_file", "edit_file"],
        **extra,
    )


def request(*tasks):
    return block(dict(plan="修改源码", tasks=tasks))


FIRST = edit("one", "修改 keys.ts，重命名 parseKey 并更新调用方")
SECOND = edit("two", "修改 route.ts 中导入和调用", "one")
PROMPT, FILES = locate.CASES["typescript"]
# Exercise model-proposed DAGs even when a local rename plan is possible.
PROMPT += " 请分步规划。"
ACK = "已在上一步同步更新，无需再次修改"


def both():
    return [write(FILES[f][1] + "\n", f) for f in ("keys.ts", "route.ts")]


async def test_overlap_requires_review_and_survives_restore():
    o = durable(request(FIRST, SECOND), *both(), "已修改", ACK, COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "complete"
    assert o.last_failure_code is None
    assert o.last_task_outcomes[1]["coverage"] == "dependency"
    assert o.last_task_outcomes[1]["write_attempts"] == 0
    review = o.client.log[-1][1][-1]["content"]
    assert "前序" in review and "normalizeKey" in review and "route.ts" in review
    assert o._on_approve.await_count == 2
    restored = durable()
    await restored.workspace_command("/restore", "")
    assert restored.loaded_complete and restored.last_task_outcomes == o.last_task_outcomes
    await restored.workspace_command("/rollback", "")
    for name, (source, _) in FILES.items():
        assert Path(name).read_text() == source + "\n"


@pytest.mark.parametrize(
    "mode",
    [
        "unrelated",
        "missing",
        "reverted",
        "denied_change",
        "unproven",
        "different",
        "no_path",
        "no_dependency",
        "shell",
    ],
)
async def test_no_blanket_success_for_overlap(mode):
    second = dict(SECOND)
    calls = both()
    result = ACK
    if mode == "unrelated":
        calls = calls[:1]
    if mode == "missing":
        second["description"] = "修改 route.ts 和 display.ts"
    if mode == "reverted":
        calls.append(write(FILES["route.ts"][0] + "\n", "route.ts"))
    if mode == "denied_change":
        result = "无法完成，尚未修改"
    if mode == "unproven":
        result = "done"
    if mode == "different":
        second["description"] = "修改 route.ts 中的 extractUserId 函数"
    if mode == "no_path":
        second["description"] = "修改调用方"
    if mode == "no_dependency":
        second["depends_on"] = []
    if mode == "shell":
        second["tools_needed"] = ["edit_file", "exec_shell"]
    o = agent(request(FIRST, second), *calls, "已修改", result, COMPLETE)
    o.config.agent.max_workers = 1
    await o.process(PROMPT)
    assert o.last_status == "unverified"
    assert o.last_task_outcomes[1]["failure_code"] == "no_task_change"
    assert not o.last_task_outcomes[1]["coverage"]
    assert o.last_failure_code


async def test_two_different_edits_same_path_are_both_executed():
    first = edit("one", "修改 data.py 中的 user")
    second = edit("two", "修改 data.py 中的 password", "one")
    o = agent(
        request(first, second),
        write("user=1", "data.py"),
        "ok",
        write("user=1\npassword=2", "data.py"),
        "ok",
        COMPLETE,
    )
    await o.process("修改 data.py 的两个字段")
    assert o.last_status == "complete" and o._on_approve.await_count == 2
    assert all(not t["coverage"] for t in o.last_task_outcomes)


async def test_approved_dag_is_deduplicated_before_execution():
    a = edit("a", "修改 keys.ts")
    duplicate = dict(a, id="b")
    child = edit("c", "修改 route.ts", "a", "b")
    key, route = both()
    o = agent(request(a, duplicate, child), key, "ok", route, "ok", COMPLETE)
    await o.process(PROMPT)
    tasks = o._on_plan_approval.await_args.args[1]
    assert [t["id"] for t in tasks] == ["a", "c"]
    assert tasks[1]["deps"] == ["a"]
    assert len(o.client.log) == 6 and o.last_status == "complete"
    assert o.last_merged_tasks == 1


def test_model_cannot_mark_task_covered_or_insert_failure_details():
    plan = Plan.from_dict(
        dict(
            tasks=[
                dict(
                    SECOND,
                    depends_on=[],
                    coverage="duplicate",
                    failure_code="private",
                    changed_files=["route.ts"],
                )
            ]
        )
    )
    assert not plan.tasks[0].coverage and not plan.tasks[0].failure_code
    assert not plan.tasks[0].changed_files


async def test_failure_category_contains_no_untrusted_text():
    item = edit("secret-task-name", "修改 secret_file.py")
    o = durable(request(item), "secret-result", COMPLETE)
    await o.process("修改 secret_file.py 中的调用逻辑")
    assert o.last_failure_code == "no_write"
    assert o.last_task_outcomes[0]["failure_code"] == "no_task_change"
    assert "secret" not in json.dumps(o.last_task_outcomes)
    assert o.checkpoints.load("").failure_code == "no_write"


async def test_check_failed_is_never_covered():
    o = agent(request(FIRST, SECOND), *both(), "ok", ACK, COMPLETE)
    o.config.agent.verify_command = "exit 1"
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "check_failed"
    assert o.last_task_outcomes[1]["coverage"] == "dependency"


async def test_serial_duplicate_uses_no_second_worker_and_still_reviews():
    a = edit("a", "修改 data.py 中的 target")
    o = agent(
        request(a, dict(a, id="b", depends_on=["a"])),
        write("target=1", "data.py"),
        "done",
        COMPLETE,
    )
    await o.process("修改 data.py 中的 target")
    assert o.last_status == "complete" and len(o.client.log) == 4
    assert o.last_task_outcomes[1]["coverage"] == "duplicate"
    assert o.last_task_outcomes[1]["net_files"] == 0
    assert "前序" in o.client.log[-1][1][1]["content"]
    summary = metrics(
        [
            dict(
                reported=True,
                passed=True,
                seconds=1,
                cost_cny=None,
                failure_code=None,
                task_outcomes=o.last_task_outcomes,
                merged_tasks=o.last_merged_tasks,
            )
        ]
    )
    assert summary["covered_tasks"] == 1 and summary["task_failures"] == {}


@pytest.mark.parametrize("variant", ["tools", "context", "repeat", "shell", "unspecified"])
def test_plan_does_not_fold_distinct_or_non_edit_tasks(variant):
    item = edit("a", "修改 data.py")
    if variant == "shell":
        item["tools_needed"] += ["exec_shell"]
    if variant == "unspecified":
        item["description"] = "修改一个文件"
    other = dict(item, id="b")
    if variant == "tools":
        other["tools_needed"] = ["write_file"]
    if variant == "context":
        other["context"] = "另一项修改"
    plan = Plan.from_dict({"tasks": [item, other]})
    prompt = "请重复两次" if variant == "repeat" else ""
    assert len(merge_duplicate_edits(plan, prompt).tasks) == 2


async def test_same_file_different_symbol_cannot_borrow_net_change():
    a = edit("a", "修改 data.py 中的 foo")
    b = edit("b", "修改 data.py 中的 bar", "a")
    Path("data.py").write_text("foo=0\nbar=0")
    o = agent(request(a, b), write("foo=1\nbar=0", "data.py"), "ok", ACK, COMPLETE)
    await o.process("修改 data.py 中的两个字段")
    assert o.last_status == "unverified" and o.last_failure_code == "no_task_change"


async def test_recheck_after_review_rejects_external_changes():
    o = agent(request(FIRST, SECOND), *both(), "ok", ACK, COMPLETE)
    original = o.client.collect_stream

    async def respond(**kwargs):
        if kwargs.get("json_output"):
            Path("route.ts").write_text("external\n")
        return await original(**kwargs)

    o.client.collect_stream = respond
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "snapshot_conflict"


async def test_noop_write_is_not_a_read_only_confirmation():
    o = agent(request(FIRST, SECOND), *both(), "ok", both()[1], ACK, COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "no_task_change"


async def test_traced_dependency_survives_interrupted_review():
    o = durable(request(FIRST, SECOND), *both(), "ok", ACK, RuntimeError("review interrupted"))
    with pytest.raises(RuntimeError):
        await o.process(PROMPT)
    restored = durable(COMPLETE)
    await restored.workspace_command("/restore", "")
    assert restored.last_status == "complete" and len(restored.client.log) == 1
    assert restored.last_task_outcomes[-1]["coverage"] == "dependency"


async def test_dependency_acknowledgement_does_not_override_bad_review():
    o = agent(request(FIRST, SECOND), *both(), "ok", ACK, "oops", "still bad")
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "invalid_review"


async def test_failed_tool_cannot_be_hidden_by_dependency():
    o = agent(
        request(FIRST, SECOND),
        *both(),
        "ok",
        call("edit_file", file_path="route.ts", old_string="not there", new_string="x"),
        ACK,
        COMPLETE,
    )
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "tool_error"
    assert o.last_task_outcomes[-1]["failure_code"] == "tool_error"
