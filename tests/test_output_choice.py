"""One approved generation with two mutually exclusive destinations."""

from pathlib import Path

import pytest

from deep_coder.agent.drafts import Draft
from deep_coder.client import BudgetExceeded
from tests.test_agent_integration import COMPLETE, block, call
from tests.test_generation import BODY, END, SVG, part
from tests.test_task_runs import durable

MAIN = "portrait.svg"
ALT = "portrait_v2.svg"
REQUEST = "画一个svg版的肖像"
DRAWING = SVG + BODY + END
SUMMARY = (
    f"绘制 SVG，输出到工作区根目录的 {MAIN}（若确认是绘画草稿可直接覆盖；"
    f"若内容无关则改写为 {ALT}）。"
)
DESC = (
    f"用 write_file 生成单文件 SVG。写入前先用 read_file 查看已存在的 {MAIN} "
    f"是否为旧版绘画草稿：若是则直接覆盖，若无关则写入 {ALT} 并说明。"
)
READ = call("read_file", file_path=MAIN)


def plan(desc=DESC, summary=SUMMARY):
    return block(
        dict(
            plan=summary,
            tasks=[dict(id="t1", description=desc, tools_needed=["read_file", "write_file"])],
        )
    )


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    Path(MAIN).write_text("old")


@pytest.mark.parametrize("target", [MAIN, ALT])
@pytest.mark.parametrize("parts", [True, False])
async def test_both_approved_choices_work_once(target, parts):
    actions = (
        [part(1, SVG, name=target), part(2, BODY + END, True, target)]
        if parts
        else [call("write_file", file_path=str(Path.cwd() / target), content=DRAWING)]
    )
    o = durable(plan(), READ, *actions, COMPLETE)
    await o.process(REQUEST)
    assert o.last_status == "complete", o.conversation[-1]["content"]
    assert o.last_rounds[0]["write_attempts"] == 1
    assert Path(target).read_text() == DRAWING
    assert not Path(ALT).exists() if target == MAIN else Path(MAIN).read_text() == "old"
    assert o._on_approve.await_count == 1
    context = o.client.log[1][1][0]["content"]
    assert MAIN in context and ALT in context and "二选一" in context
    assert target in o.conversation[-1]["content"]
    assert len(o.client.log) == len(actions) + 3
    assert f"实际写入 {target}" in str(o.client.log[-1][1])
    assert "old" in str(o.client.log[-1][1])


async def test_unapproved_third_target_rejected():
    o = durable(plan(), READ, part(1, DRAWING, True, "unrelated.svg"))
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch"
    assert not o._on_approve.await_count and not Path("unrelated.svg").exists()


async def test_cannot_change_the_choice_during_generation():
    o = durable(plan(), READ, part(1, SVG, name=MAIN), part(2, END, True, ALT))
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch" and not o._on_approve.await_count
    assert o.checkpoints.load("").plan.tasks[0].draft.parts == [SVG]
    assert Path(MAIN).read_text() == "old" and not Path(ALT).exists()


@pytest.mark.parametrize("target", [MAIN, ALT])
async def test_partial_draft_pins_choice_across_restore(target):
    o = durable(plan(), READ, part(1, SVG, name=target), BudgetExceeded("stop"))
    with pytest.raises(BudgetExceeded):
        await o.process(REQUEST)
    restored = durable(part(2, BODY + END, True, target), COMPLETE)
    await restored.workspace_command("/restore", "")
    assert restored.last_status == "complete"
    assert Path(target).read_text() == DRAWING and restored._on_approve.await_count == 1
    assert restored.checkpoints.load("").plan.tasks[0].output_path in ("", target)


async def test_legacy_empty_draft_wrongly_bound_to_backup_is_recoverable():
    o = durable(plan(), READ, part(1, DRAWING, True, "offscope.svg"))
    await o.process(REQUEST)
    saved = o.checkpoints.load("")
    task = saved.plan.tasks[0]
    task.draft = Draft.start(Path.cwd(), ALT)
    task.output_path = ALT
    o.checkpoints.save(saved)
    r = durable(READ, part(1, DRAWING, True, MAIN), COMPLETE)
    await r.workspace_command("/restore", saved.id)
    assert r.last_status == "complete" and Path(MAIN).read_text() == DRAWING
    assert not Path(ALT).exists()


async def test_followup_must_not_switch_to_unused_alternative():
    more = block(dict(status="continue", reason="more")) + "\n" + plan(f"写入 {ALT}", f"补做 {ALT}")
    o = durable(plan(), READ, part(1, DRAWING, True, MAIN), more)
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch" and o._on_plan_approval.await_count == 1
    assert Path(MAIN).read_text() == DRAWING and not Path(ALT).exists()


async def test_existing_primary_requires_actual_read_before_writing():
    o = durable(plan(), part(1, DRAWING, True, MAIN))
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch" and not o._on_approve.await_count
    assert Path(MAIN).read_text() == "old"


async def test_pause_and_restore_reuses_selected_backup_without_another_read():
    o = durable(plan(), READ, part(1, DRAWING, True, ALT))
    o._on_approve.return_value = None
    await o.process(REQUEST)
    saved = o.checkpoints.load("")
    assert saved.plan.tasks[0].draft.path == ALT and saved.failure_code == "approval_pending"
    r = durable(COMPLETE)
    await r.workspace_command("/restore", saved.id)
    assert r.last_status == "complete" and len(r.client.log) == 1
    assert Path(MAIN).read_text() == "old" and Path(ALT).read_text() == DRAWING
    assert "old" in str(r.client.log[-1][1])


@pytest.mark.parametrize("target", [MAIN, ALT])
async def test_change_during_branch_selection_cannot_be_clobbered(target):
    o = durable(plan(), READ, part(1, DRAWING, True, target))
    stream = o.client.collect_stream

    async def race(*args, **kwargs):
        if len(o.client.log) == 2:
            Path(target).write_text("manual")
        return await stream(*args, **kwargs)

    o.client.collect_stream = race
    await o.process(REQUEST)
    assert o.last_failure_code == "snapshot_conflict" and not o._on_approve.await_count
    assert Path(target).read_text() == "manual"


@pytest.mark.parametrize(
    "prompt",
    [
        "请绘制并保存为 portrait.svg",
        "请绘制并保存为 portrait.svg 和 portrait_v2.svg",
        "请绘制 SVG，不要修改 portrait.svg",
    ],
)
async def test_conditional_plan_cannot_override_user_constraints(prompt):
    o = durable(plan(), READ, part(1, DRAWING, True, ALT))
    await o.process(prompt)
    assert o.last_failure_code == "path_mismatch" and not o._on_approve.await_count
    assert not Path(ALT).exists()


@pytest.mark.parametrize(
    "other", ["sub/portrait_v2.svg", "../portrait_v2.svg", ".git/portrait_v2.svg"]
)
async def test_plan_cannot_use_other_directories_as_fallback(other):
    o = durable(plan(DESC.replace(ALT, other), SUMMARY.replace(ALT, other)))
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch" and len(o.client.log) == 1


async def test_alternatives_apply_to_markdown_and_approval_rejection_still_blocks():
    desc = "先读取 guide.md，若是旧指南就覆盖，否则另存为 guide_v2.md"
    Path("guide.md").write_text("unrelated")
    o = durable(
        plan(desc, desc),
        call("read_file", file_path="guide.md"),
        part(1, "# guide", True, "guide_v2.md"),
    )
    o._on_approve.return_value = False
    await o.process("请生成一个 Markdown 文件")
    assert o.last_denied and not Path("guide_v2.md").exists()
    assert Path("guide.md").read_text() == "unrelated"


async def test_project_reference_is_never_an_implicit_writable_alternative():
    desc = f"参考 {MAIN}，若内容足够就直接写入 {ALT}。"
    o = durable(plan(desc, desc), READ, part(1, DRAWING, True, MAIN))
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch" and not o._on_approve.await_count
    assert Path(MAIN).read_text() == "old"


@pytest.mark.parametrize("target", [MAIN, ALT])
@pytest.mark.parametrize("check", ["read_file", "exec_shell"])
async def test_direct_verifier_follows_actual_output(target, check):
    conditional = block(
        dict(
            plan=SUMMARY,
            tasks=[
                dict(id="draw", description=DESC, tools_needed=["read_file", "write_file"]),
                dict(
                    id="check",
                    description=f"校验实际生成的 {MAIN} 或 {ALT}",
                    tools_needed=[check],
                    depends_on=["draw"],
                ),
            ],
        )
    )
    action = (
        call("read_file", file_path=target)
        if check == "read_file"
        else call("exec_shell", command=f"cat {target}")
    )
    o = durable(conditional, READ, part(1, DRAWING, True, ALT), action, "checked", COMPLETE)
    await o.process(REQUEST)
    if target == ALT:
        assert o.last_status == "complete", o.conversation[-1]["content"]
    else:
        assert o.last_failure_code == "path_mismatch"
        assert o._on_approve.await_count == 1
    assert Path(MAIN).read_text() == "old"
    assert Path(ALT).read_text() == DRAWING
