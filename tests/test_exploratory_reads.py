"""Exploration can be superseded, but cannot prove a successful edit."""

import json
from pathlib import Path

import pytest

from deep_coder.agent.routing import needs_pro_review
from deep_coder.agent.task import Plan, Task
from tests.test_agent_integration import COMPLETE, block, call
from tests.test_overlap import FILES, PROMPT, edit, request
from tests.test_task_runs import agent, durable, write


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, (src, _) in FILES.items():
        Path(name).write_text(src + "\n")


def read(name):
    return call("read_file", file_path=name)


def replace(name):
    before, after = FILES[name]
    return call("edit_file", file_path=name, old_string=before, new_string=after)


def batch(*calls):
    return {"tool_calls": [dict(c["tool_calls"][0], id=str(i)) for i, c in enumerate(calls)]}


PLAN = request(edit("rename", "修改 keys.ts 和 route.ts，同步导出和调用方"))
READS = batch(read("keys.ts"), read("route.ts"))
EDITS = batch(replace("keys.ts"), replace("route.ts"))
MISSES = batch(read("unknown.ts"), read("src/other.ts"), read("."))


@pytest.mark.parametrize("order", ["before", "after", "together", "exact_only"])
async def test_exploration_plus_real_rename_reaches_review(order):
    calls = {
        "before": [MISSES, READS, EDITS],
        "after": [READS, EDITS, MISSES],
        "together": [batch(read("."), read("keys.ts"), read("unknown.ts")), EDITS],
        "exact_only": [MISSES, EDITS],
    }[order]
    o = durable(PLAN, *calls, "已修改", COMPLETE)
    await o.process(PROMPT + " 无需测试。")
    assert o.last_status == "complete"
    assert o._on_approve.await_count == 2
    assert o.last_rounds[0]["unresolved_tool_errors"] == 0
    count = 2 if order == "together" else 3
    assert o.last_rounds[0]["recovered_reads"] == count
    assert sum(o.last_rounds[0]["tool_errors"].values()) == count
    assert "unknown" not in json.dumps(o.last_rounds)
    assert "探查" in o.client.log[-1][1][-1]["content"]
    restored = durable()
    await restored.workspace_command("/restore", "")
    assert restored.last_rounds == o.last_rounds and not restored.client.log


@pytest.mark.parametrize(
    "origin", ["request", "plan", "task", "context", "reference", "unsupported", "outside", "write"]
)
async def test_required_or_unsafe_failure_remains_blocking(origin):
    prompt = PROMPT
    plan = PLAN
    failure = read("required.ts")
    if origin == "request":
        prompt += " 必须读取 required.ts。"
    elif origin == "plan":
        plan = block(dict(plan="读取 required.ts", tasks=[edit("t", "修改 keys.ts 和 route.ts")]))
    elif origin == "task":
        plan = request(edit("rename", "读取 required.ts 后修改 keys.ts 和 route.ts"))
    elif origin == "context":
        plan = request(edit("rename", "修改 keys.ts 和 route.ts", context="依据 required.ts"))
    elif origin == "reference":
        prompt += " 参考 required.ts 并保持原样。"
    elif origin == "unsupported":
        failure = read("config.json")
    elif origin == "outside":
        failure = read("../outside.ts")
    elif origin == "write":
        failure = call("edit_file", file_path="missing.ts", old_string="x", new_string="y")
    o = agent(plan, failure, READS, EDITS, "已修改", COMPLETE)
    await o.process(prompt)
    assert o.last_status == "unverified" and o.last_failure_code == "tool_error"
    assert o.last_rounds[0]["unresolved_tool_errors"] == 1


async def test_write_to_unread_file_is_not_proof_of_correct_location():
    o = agent(PLAN, MISSES, write("example", "unrelated.ts"), "done", COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "tool_error"


async def test_missing_caller_is_still_detected():
    o = agent(request(edit("a", "修改 keys.ts")), MISSES, replace("keys.ts"), "ok", COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "inconsistent_files"


async def test_review_and_worker_see_indexed_paths_and_actual_capabilities():
    o = agent(PLAN, READS, EDITS, "ok", COMPLETE)
    o.config.shell_allowed = False
    o.tool_registry.hidden_tools.update({"list_files", "grep_files", "glob_files"})
    await o.process(PROMPT)
    worker = o.client.log[1][1][0]["content"]
    assert "route.ts" in worker and "parseKey" in worker and "display.ts" in worker
    assert "function displayKey" not in worker
    review = o.client.log[-1][1]
    assert "read_file" in review[0]["content"] and "exec_shell" not in review[0]["content"]
    assert "grep_files" not in review[0]["content"]
    evidence = review[-1]["content"].split("Runtime evidence:")[-1]
    assert "静态" in evidence and "route.ts" in evidence and "normalizeKey" in evidence
    assert "parseKey" in evidence and "3 个" in evidence


@pytest.mark.parametrize(
    "text", ["删除旧导出 parseKey", "删除旧的导出并更新引用", "delete the old export"]
)
def test_removing_a_named_export_alone_does_not_require_pro(text):
    assert not needs_pro_review(Plan(text, [Task("x", text)]))


@pytest.mark.parametrize(
    "text", ["删除文件", "删除旧导出文件", "删除旧导出并修改权限", "delete user records"]
)
def test_sensitive_deletion_still_escalates(text):
    assert needs_pro_review(Plan(text, [Task("x", text)]))


async def test_required_read_error_survives_retry_and_resume():
    from deep_coder.client import BudgetExceeded

    o = durable(PLAN, read("required.ts"), "未找到", BudgetExceeded("pause"))
    with pytest.raises(BudgetExceeded):
        await o.process(PROMPT + " 必读 required.ts。")
    restored = durable(READS, EDITS, "done", COMPLETE)
    await restored.workspace_command("/restore", "")
    assert restored.last_status == "unverified"
    assert restored.last_failure_code == "tool_error"
    assert restored.last_rounds[0]["unresolved_tool_errors"] == 1


async def test_failed_check_does_not_become_success_after_recovery():
    o = agent(PLAN, MISSES, READS, EDITS, "ok", COMPLETE)
    o.config.agent.verify_command = "exit 1"
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "check_failed"
    assert o.last_rounds[0]["recovered_reads"] == 3


async def test_optional_read_does_not_override_reviewer_rejection():
    o = agent(PLAN, MISSES, READS, EDITS, "ok", "bad", "invalid")
    await o.process(PROMPT)
    assert o.last_status == "unverified" and o.last_failure_code == "invalid_review"


async def test_probe_evidence_does_not_authorize_read_only_requests():
    o = agent(
        request(dict(id="look", description="读取目录", tools_needed=["read_file"])),
        batch(read("missing.ts"), read("keys.ts")),
        "ok",
        read("keys.ts"),
        "ok",
        COMPLETE,
    )
    await o.process("核对仓库现状")
    assert o.last_status == "unverified" and o.last_failure_code == "tool_error"


async def test_new_file_and_reverted_edits_cannot_resolve_probes():
    for actions in [
        [write("new", "new.ts")],
        [replace("keys.ts"), write(FILES["keys.ts"][0] + "\n", "keys.ts")],
    ]:
        o = agent(PLAN, MISSES, *actions, "done", COMPLETE)
        await o.process(PROMPT)
        assert o.last_status == "unverified" and o.last_failure_code == "tool_error"


async def test_verified_write_after_read_is_evidence():
    from deep_coder.reporting import metrics

    o = agent(
        PLAN,
        MISSES,
        READS,
        *(write(FILES[name][1] + "\n", name) for name in ("keys.ts", "route.ts")),
        "ok",
        COMPLETE,
    )
    await o.process(PROMPT)
    assert o.last_status == "complete"
    stats = metrics([dict(passed=True, reported=True, cost_cny=0, seconds=1, rounds=o.last_rounds)])
    assert stats["recovered_reads"] == 3
    assert stats["tool_errors"] == {"not_found": 2, "wrong_file_type": 1}
