"""A checked, bounded rename may be planned locally but cannot self-certify."""

import json
from pathlib import Path

import pytest

from benchmarks import locate
from deep_coder.agent.routing import requested_rename
from tests.test_agent_integration import COMPLETE, call
from tests.test_exploratory_reads import EDITS, MISSES, batch, replace
from tests.test_task_runs import agent, durable, write

PROMPT, FILES = locate.CASES["typescript"]


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, (src, _) in FILES.items():
        Path(name).write_text(src + "\n")


@pytest.mark.parametrize("suffix", ["", " 仅修改指定内容，无需测试。"])
async def test_joint_edit_still_requires_approval_review_and_restore(suffix):
    o = durable(MISSES, EDITS, "done", COMPLETE)
    await o.process(PROMPT + suffix)
    assert o.last_status == "complete" and o.last_failure_code is None
    assert o.last_route.edit_paths == ("keys.ts", "route.ts")
    assert o.last_route.shortcut == "rename"
    assert len(o._on_plan_approval.await_args.args[1]) == 1
    description = o._on_plan_approval.await_args.args[1][0]["desc"]
    assert "keys.ts" in description and "route.ts" in description
    assert o._on_approve.await_count == 2
    assert o.last_rounds[0]["recovered_reads"] == 3
    assert [role.value for role, _ in o.client.log] == ["flash"] * 4
    assert "write_file" not in o.client.log[-1][1][0]["content"]
    assert "route.ts 从 keys.ts 导入 normalizeKey" in o.client.log[-1][1][-1]["content"]
    saved = o.checkpoints.load("")
    assert saved.plan.tasks[0].edit_paths == o.last_route.edit_paths
    assert saved.plan.tasks[0].requires_change
    restored = durable()
    await restored.workspace_command("/restore", "")
    assert restored.loaded_complete and not restored.client.log
    await restored.workspace_command("/rollback", "")
    for name, (src, _) in FILES.items():
        assert Path(name).read_text() == src + "\n"


async def test_rename_does_not_skip_review_after_verify_command():
    o = durable(EDITS, "done", RuntimeError("offline"))
    o.config.agent.verify_command = 'python -c "print(1)"'
    with pytest.raises(RuntimeError, match="offline"):
        await o.process(PROMPT)
    assert o.last_check
    restored = durable(COMPLETE)
    restored.config.agent.routing_mode = "quality"
    await restored.workspace_command("/restore", "")
    assert restored.last_status == "complete"
    assert len(restored.client.log) == 1 and restored.client.log[0][0].value == "pro"
    assert restored.checkpoints.load("").route.edit_paths == ("keys.ts", "route.ts")


async def test_proposal_must_match_stored_scope():
    o = durable(EDITS, "done", COMPLETE)
    await o.process(PROMPT)
    path = o.checkpoints._path(o.last_run_id)
    data = json.loads(path.read_text())
    data["run"]["route"]["edit_paths"].append("display.ts")
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="改名范围"):
        o.checkpoints.load(o.last_run_id)


@pytest.mark.parametrize(
    "invalid",
    [
        call("edit_file", file_path="display.ts", old_string="return s", new_string="return ''"),
        call("multi_edit_file", file_path="display.ts", edits=[]),
        write("extra", "keys.ts"),
        call("exec_shell", command="echo test"),
    ],
)
async def test_out_of_scope_denied_before_approval(invalid):
    o = agent(invalid)
    await o.process(PROMPT)
    assert o.last_denied and o.last_status != "complete"
    assert not o._on_approve.await_count
    assert all(Path(name).read_text() == src + "\n" for name, (src, _) in FILES.items())


def comment(name):
    old = FILES[name][0]
    return call("edit_file", file_path=name, old_string=old, new_string="// normalizeKey\n" + old)


@pytest.mark.parametrize(
    "actions",
    [
        replace("keys.ts"),
        batch(comment("keys.ts"), comment("route.ts")),
        batch(replace("keys.ts"), comment("route.ts")),
        batch(comment("keys.ts"), replace("route.ts")),
        batch(
            replace("keys.ts"),
            call(
                "edit_file",
                file_path="route.ts",
                old_string=FILES["route.ts"][0],
                new_string="export const route = (s:string) => s;",
            ),
        ),
    ],
)
async def test_two_writes_cannot_substitute_for_a_real_rename(actions):
    o = agent(actions, "done", COMPLETE)
    await o.process(PROMPT)
    assert o.last_status == "unverified"
    assert o.last_failure_code in {"inconsistent_files", "missing_target"}


async def test_python_rename_with_two_importers():
    before = "def old_key(s): return s"
    Path("helpers.py").write_text(before)
    edits = [
        call("edit_file", file_path="helpers.py", old_string="old_key", new_string="fresh_key")
    ]
    for name in ("view.py", "cli.py"):
        body = "from helpers import old_key\nprint(old_key('x'))"
        Path(name).write_text(body)
        edits.append(
            call(
                "edit_file",
                file_path=name,
                old_string=body,
                new_string=body.replace("old_key", "fresh_key"),
            )
        )
    o = agent(batch(*edits), "done", COMPLETE)
    await o.process("Rename old_key to fresh_key and update callers.")
    assert o.last_status == "complete" and o._on_approve.await_count == 3
    assert o.last_route.edit_paths == ("helpers.py", "cli.py", "view.py")


@pytest.mark.parametrize(
    "reason",
    [
        "collision",
        "duplicate",
        "missing",
        "ambiguous",
        "sensitive",
        "many",
        "manual",
        "hidden",
        "repeat",
        "mode",
        "extra",
    ],
)
async def test_ordinary_planning_when_scope_is_not_certain(reason):
    o = agent("需要规划")
    prompt = PROMPT
    if reason == "duplicate":
        Path("other.ts").write_text(FILES["keys.ts"][0])
    if reason == "collision":
        Path("keys.ts").write_text(FILES["keys.ts"][0] + "\nexport function normalizeKey() {}")
    if reason == "missing":
        Path("route.ts").unlink()
    if reason == "ambiguous":
        Path("other.ts").write_text("import * as x from './keys.ts';")
    if reason == "sensitive":
        Path("route.ts").rename("auth.ts")
    if reason == "many":
        for i in range(3):
            Path(f"other{i}.ts").write_text(FILES["route.ts"][0])
    if reason == "manual":
        o.config.agent.auto_approve_reads = False
    if reason == "hidden":
        o.tool_registry.hidden_tools.add("edit_file")
    if reason == "repeat":
        prompt += "做两次"
    if reason == "mode":
        o.config.agent.routing_mode = "quality"
    if reason == "extra":
        prompt += "并运行测试"
    await o.process(prompt)
    assert not o.last_route.shortcut and o.last_status != "complete"
    assert not o._on_approve.await_count


@pytest.mark.parametrize(
    "prompt",
    [
        PROMPT + " 参考 test.ts",
        PROMPT + " 删除数据",
        PROMPT + " 请分步规划。",
        PROMPT + " 保留旧导出",
        "如何把 old_key 重命名为 fresh_key 并更新调用方",
        "rename old_key to fresh_key",
        "rename item to ITEM and update imports",
        "rename one to two and rename three to four, update callers",
        "do not rename old_key to fresh_key or change imports",
        "检查将 old_key 重命名为 fresh_key 并更新导入的影响",
        "将 api.old_key 重命名为 fresh_key 并更新导入",
        "show me how to rename old_key to fresh_key and update imports",
    ],
)
def test_conservative_request_detection(prompt):
    assert requested_rename(prompt) is None
