"""Offline regression cases for atomic long-form generation and resuming drafts."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deep_coder.client import BudgetExceeded, DeepSeekClient, OutputTruncated
from deep_coder.config import Config, ModelConfig
from tests.test_agent_integration import COMPLETE, block, call
from tests.test_budget_routing import chunk
from tests.test_task_runs import agent, durable

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 80">'
BODY = '<defs><linearGradient id="bg"/></defs><path fill="url(#bg)" d="M0 0L5 5"/>'
END = "<title>微笑</title></svg>"
REQUEST = "请画一幅自包含的 SVG 肖像，使用渐变和 path，禁止外部引用。"
NAME = "portrait.svg"


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))


def generate(name=NAME, verify=False):
    tasks = [dict(id="draw", description="重写 " + name, tools_needed=["read_file", "write_file"])]
    if verify:
        tasks.append(
            dict(
                id="verify",
                description="核对 " + name + " 的格式",
                tools_needed=["read_file"],
                depends_on=["draw"],
            )
        )
    return block(dict(plan="生成 " + name, tasks=tasks))


def part(index, text, final=False, name=NAME):
    return call("write_file_part", file_path=name, index=index, content=text, final=final)


async def truncated():
    client = DeepSeekClient(Config(model=ModelConfig(api_key="local-only")))

    async def reply():
        event = chunk(None, "length")
        event.choices[0].delta.tool_calls = [
            SimpleNamespace(
                index=0,
                id="w",
                function=SimpleNamespace(
                    name="write_file", arguments='{"file_path":"other.svg","content":"PRIVATE'
                ),
            )
        ]
        yield event

    client._client.chat.completions.create = AsyncMock(return_value=reply())
    try:
        with pytest.raises(OutputTruncated) as error:
            await client.collect_stream([])
        assert client.usage.total_requests == 1
        assert "PRIVATE" not in str(error.value)
        return error.value
    finally:
        await client.aclose()


async def test_truncation_preserves_reads_and_only_commits_complete_file():
    path = Path(NAME)
    path.write_text("original")
    path.chmod(0o640)
    o = durable(
        generate(),
        call("read_file", file_path=NAME),
        await truncated(),
        part(1, SVG),
        part(2, BODY),
        part(3, END, True),
        COMPLETE,
    )

    async def approve(name, args):
        assert path.read_text() == "original"
        assert name == "write_file" and json.loads(args) == {
            "file_path": NAME,
            "content": SVG + BODY + END,
        }
        return True

    o._on_approve.side_effect = approve
    await o.process(REQUEST)
    assert o.last_status == "complete"
    assert path.read_text() == SVG + BODY + END and path.stat().st_mode & 0o777 == 0o640
    assert o.last_rounds[0]["write_attempts"] == 1 and not o.last_followups
    assert not Path("other.svg").exists()
    assert o._on_approve.await_count == 1
    assert "original" in str(o.client.log[3][1]) and "write_file_part" in str(o.client.log[3][1])
    assert "PRIVATE" not in str(o.client.log)
    assert "SVG" in o.client.log[-1][1][-1]["content"]
    assert str(len((SVG + BODY + END).encode())) in o.conversation[-1]["content"]
    assert not o.checkpoints.load("").plan.tasks[0].draft
    o._on_approve.side_effect = None
    await o.workspace_command("/rollback", "")
    assert path.read_text() == "original"


async def test_two_clips_stop_before_pro_and_keep_cause():
    o = durable(generate(verify=True), await truncated(), await truncated())
    await o.process(REQUEST)
    assert o.last_status == "unverified" and o.last_failure_code == "output_truncated"
    assert [r.value for r, _ in o.client.log] == ["flash"] * 3
    assert [t["failure_code"] for t in o.last_task_outcomes] == ["output_truncated", "blocked"]
    assert o.last_rounds[0]["file_issue"] == "no_write"
    assert "长度" in o.conversation[-1]["content"] and "未写入" in o.conversation[-1]["content"]
    assert o.checkpoints.load("").failure_code == "output_truncated"
    assert not Path(NAME).exists()


@pytest.mark.parametrize("name", ["guide.md", "src/app.py", "index.html", "config.json"])
async def test_budget_pause_restore_and_duplicate_part(name):
    prompt = "请生成 " + name
    first, second = ('{"lang":', '"中文"}') if name.endswith(".json") else ("first\n", "second\n")
    o = durable(generate(name), part(1, first, name=name), BudgetExceeded("pause"))
    with pytest.raises(BudgetExceeded):
        await o.process(prompt)
    assert not Path(name).exists()
    r = durable(part(1, first, name=name), part(2, second, True, name), COMPLETE)
    await r.workspace_command("/restore", "")
    assert r.last_status == "complete" and Path(name).read_text() == first + second
    assert first.strip() in r.client.log[0][1][1]["content"]
    assert r._on_approve.await_count == 1


async def test_external_change_during_pause():
    o = durable(generate(), part(1, SVG), BudgetExceeded("pause"))
    with pytest.raises(BudgetExceeded):
        await o.process(REQUEST)
    Path(NAME).write_text("other")
    r = durable(part(2, END, True), COMPLETE)
    await r.workspace_command("/restore", "")
    assert r.last_failure_code == "snapshot_conflict" and not r._on_approve.await_count
    assert Path(NAME).read_text() == "other"


async def test_file_changed_during_approval():
    async def change(*_):
        Path(NAME).write_text("other")
        return True

    o = agent(generate(), part(1, SVG), part(2, END, True), COMPLETE)
    o._on_approve.side_effect = change
    await o.process(REQUEST)
    assert o.last_status != "complete" and Path(NAME).read_text() == "other"
    assert o.last_failure_code == "snapshot_conflict"


async def test_cancel_and_resume():
    o = durable(generate(), part(1, SVG))
    original = o.client.collect_stream

    async def interrupt(*args, **kwargs):
        if len(o.client.log) == 2:
            raise asyncio.CancelledError
        return await original(*args, **kwargs)

    o.client.collect_stream = interrupt
    with pytest.raises(asyncio.CancelledError):
        await o.process(REQUEST)
    assert not Path(NAME).exists()
    r = durable(part(2, BODY + END, True), COMPLETE)
    await r.workspace_command("/restore", "")
    assert r.last_status == "complete" and Path(NAME).read_text() == SVG + BODY + END


@pytest.mark.parametrize(
    "bad",
    [
        "<svg/>",
        SVG,
        SVG + '<image href="https://example.org/x"/>' + END,
        SVG + "<script>alert(0)</script>" + END,
        SVG + '<style>@import "https://example.org/a.css";</style>' + END,
        SVG + '<rect fill="url(https://example.org/x)"/>' + END,
        SVG.replace("100 80", "0 80") + END,
        '<!DOCTYPE svg [<!ENTITY test "test">]>' + SVG + END,
        SVG + '<g onclick="doSomething()"/>' + END,
    ],
)
async def test_invalid_static_svg_cannot_destroy_valid_original(bad):
    Path(NAME).write_text(SVG + BODY + END)
    o = durable(generate(), call("write_file", file_path=NAME, content=bad))
    await o.process(REQUEST)
    assert o.last_failure_code == "invalid_artifact" and not o._on_approve.await_count
    assert Path(NAME).read_text() == SVG + BODY + END
    assert o.checkpoints.load("").failure_code == "invalid_artifact"


@pytest.mark.parametrize("wrong", ["elsewhere/portrait.svg", "../portrait.svg", "other.svg"])
async def test_model_cannot_redirect_write(wrong):
    o = agent(generate(), part(1, SVG), part(2, END, True, wrong))
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch" and not o._on_approve.await_count
    assert not Path(NAME).exists()


async def test_plan_drift_stopped_before_followup_or_command():
    bad = generate(str(Path.cwd().parent / "misspelled" / NAME), verify=True)
    followup = block(dict(status="continue", reason="needs work")) + "\n" + bad
    o = agent(
        generate(str(Path.cwd() / NAME)),
        call("write_file", file_path=NAME, content=SVG + END),
        "done",
        followup,
    )
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch"
    assert o._on_plan_approval.await_count == 1
    assert len(o.client.log) == 4
    assert Path(NAME).read_text() == SVG + END


@pytest.mark.parametrize(
    "action",
    [
        part(1, END, True),
        part(3, END, True),
        part(1, "different"),
        call("write_file", file_path=NAME, content=SVG + END),
        call("exec_shell", command="echo test"),
        "already done",
    ],
)
async def test_incomplete_or_mixed_draft_stays_private(action):
    o = agent(generate(), part(1, SVG), action)
    await o.process(REQUEST)
    assert o.last_failure_code == "incomplete_draft" and o.last_status == "unverified"
    assert not o._on_approve.await_count and not Path(NAME).exists()


async def test_denied_draft_does_not_write_or_replay():
    o = durable(generate(), part(1, SVG), part(2, END, True))
    o._on_approve.return_value = False
    await o.process(REQUEST)
    assert o.last_denied and o.last_failure_code == "denied" and not Path(NAME).exists()
    with pytest.raises(ValueError, match="拒绝"):
        await durable().workspace_command("/restore", "")


async def test_cannot_restore_draft_without_write_permission():
    o = durable(generate(), part(1, SVG), BudgetExceeded("pause"))
    with pytest.raises(BudgetExceeded):
        await o.process(REQUEST)
    r = durable()
    r.tool_registry.hidden_tools.add("write_file")
    await r.workspace_command("/restore", "")
    assert r.last_denied and not r.client.log
    assert not Path(NAME).exists()


async def test_long_document_context_is_bounded_and_commit_is_reviewed():
    name = "tutorial.md"
    pages = [f"page {i}\n" + ("内容" * 1800) + "\n" for i in range(8)]
    o = agent(
        generate(name), *[part(i + 1, text, i == 7, name) for i, text in enumerate(pages)], COMPLETE
    )
    await o.process("创建 tutorial.md")
    assert o.last_status == "complete" and Path(name).read_text() == "".join(pages)
    assert len(o.client.log) == 10
    assert "page 3" not in str(o.client.log[-2][1])
    assert "Runtime evidence:" in str(o.client.log[-1][1])
    assert o._on_approve.await_count == 1


async def test_ordinary_task_does_not_advertise_drafting():
    o = agent(call("read_file", file_path=NAME), "ok")
    Path(NAME).write_text(SVG + END)
    original = o.client.collect_stream

    async def check(*args, **kwargs):
        assert all(t["function"]["name"] != "write_file_part" for t in kwargs.get("tools") or [])
        return await original(*args, **kwargs)

    o.client.collect_stream = check
    await o.process("查看 portrait.svg")
    assert o.last_status == "complete" and not o._on_approve.await_count


async def test_small_unsegmented_svg_is_structurally_verified_and_reviewed():
    body = SVG + BODY.replace("url(#bg)", "url( '#bg' )") + END
    o = agent(generate(), call("write_file", file_path=NAME, content=body), "done", COMPLETE)
    await o.process(REQUEST)
    assert o.last_status == "complete" and Path(NAME).read_text() == body
    assert "5 个元素" in o.conversation[-1]["content"]


async def test_review_truncation_after_write_does_not_repeat_it():
    o = durable(generate(), part(1, SVG + BODY + END, True), OutputTruncated())
    await o.process(REQUEST)
    assert o.last_failure_code == "output_truncated"
    assert len(o.checkpoints.load("").files) == 1
    r = durable(COMPLETE)
    await r.workspace_command("/restore", "")
    assert r.last_status == "complete" and not r._on_approve.await_count


async def test_input_reference_is_not_the_output():
    Path("template.md").write_text("reference")
    task = block(
        dict(
            plan="生成 guide.md",
            tasks=[
                dict(
                    id="render",
                    description="参考 template.md，生成 guide.md",
                    tools_needed=["read_file", "write_file"],
                )
            ],
        )
    )
    o = agent(
        task,
        call("read_file", file_path="template.md"),
        part(1, "hello", True, "guide.md"),
        COMPLETE,
    )
    await o.process("根据 template.md 生成 guide.md")
    assert o.last_status == "complete"
    assert Path("template.md").read_text() == "reference"
    assert Path("guide.md").read_text() == "hello"


@pytest.mark.parametrize("tool", ["read_file", "exec_shell"])
async def test_validator_must_not_switch_directories(tool):
    plan = block(
        dict(
            plan="绘制 SVG",
            tasks=[
                dict(id="draw", description="创建 portrait.svg", tools_needed=["write_file"]),
                dict(
                    id="verify",
                    description="核对 portrait.svg",
                    tools_needed=[tool],
                    depends_on=["draw"],
                ),
            ],
        )
    )
    action = (
        call("read_file", file_path="wrong/portrait.svg")
        if tool == "read_file"
        else call("exec_shell", command="cat wrong/portrait.svg")
    )
    o = agent(plan, part(1, SVG + END, True), action)
    await o.process(REQUEST)
    assert o.last_failure_code == "path_mismatch"
    assert o._on_approve.await_count == 1


async def test_same_basename_and_outside_initial_target_blocked():
    o = agent(generate("wrong/portrait.svg"))
    await o.process("请绘制自包含 SVG，保存为 portrait.svg 并执行校验")
    assert o.last_failure_code == "path_mismatch" and len(o.client.log) == 1
    assert not Path("wrong").exists()


async def test_repeated_identical_reads_do_not_trigger_full_retry():
    Path(NAME).write_text(SVG + END)
    read = call("read_file", file_path=NAME)
    o = agent(generate(), read, read, read)
    await o.process(REQUEST)
    assert o.last_status == "unverified" and len(o.client.log) == 4
    assert not o.last_followups and not o._on_approve.await_count


async def test_unfinished_tool_call_does_not_authorize_partial_write():
    o = agent(
        generate("readme.md"),
        call("write_file", file_path="readme.md", content="partial", final=False),
    )
    await o.process("创建 readme.md")
    assert o.last_failure_code == "incomplete_draft" and not Path("readme.md").exists()


async def test_batch_cannot_smuggle_plain_write_before_or_after_a_part():
    message = {
        "tool_calls": [
            part(1, SVG)["tool_calls"][0],
            call("write_file", file_path=NAME, content=SVG + END)["tool_calls"][0],
        ]
    }
    o = agent(generate(), message)
    await o.process(REQUEST)
    assert o.last_failure_code == "incomplete_draft" and not Path(NAME).exists()


async def test_one_part_clip_can_retry_only_the_next_segment():
    o = agent(
        generate(),
        part(1, SVG),
        OutputTruncated(("write_file_part",)),
        part(2, BODY + END, True),
        COMPLETE,
    )
    await o.process(REQUEST)
    assert o.last_status == "complete" and o.last_rounds[0]["truncations"] == 1
    assert Path(NAME).read_text() == SVG + BODY + END
    assert o.last_rounds[0]["write_attempts"] == 1


async def test_prose_only_request_never_creates_draft():
    o = agent("可以使用 XML 元素绘图。")
    await o.process("解释如何绘制 portrait.svg，不要保存。")
    assert o.last_failure_code is None and not Path(NAME).exists()


async def test_no_plan_is_not_a_successful_drawing():
    o = agent("已经完成！")
    await o.process("用SVG画一幅蒙娜丽莎")
    assert o.last_failure_code == "no_plan"


async def test_hidden_write_cannot_use_draft():
    o = agent(generate(), part(1, SVG + END, True))
    o.tool_registry.hidden_tools.add("write_file")
    await o.process(REQUEST)
    assert o.last_status != "complete" and not Path(NAME).exists()
    assert not o._on_approve.await_count


async def test_complete_generation_rejection_preserves_old_file(tmp_path, monkeypatch):
    from deep_coder.tools.file_ops import WriteFileTool

    path = tmp_path / "old.txt"
    path.write_text("before")

    def error(*args):
        raise OSError("fake disk error")

    monkeypatch.setattr("deep_coder.tools.file_ops.os.replace", error)
    result = await WriteFileTool().execute(file_path=str(path), content="after")
    assert not result.success and path.read_text() == "before"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("name", ["chart.svg", "图像/微笑.svg"])
async def test_local_drawing_keeps_plan_approval_and_review(name):
    o = agent(part(1, SVG, name=name), part(2, BODY + END, True, name), COMPLETE)
    await o.process(f"绘制自包含的 SVG 图表并保存为 {name}，分成两段。")
    assert o.last_status == "complete"
    assert "本地规划" in o.route_summary()
    assert len(o.client.log) == 3 and o._on_plan_approval.await_count == 1
    assert o._on_approve.await_count == 1 and Path(name).read_text() == SVG + BODY + END
    assert "SVG 结构校验通过" in str(o.client.log[-1][1])


async def test_drawing_local_plan_rejection_prevents_any_model_call():
    o = agent()
    o._on_plan_approval.return_value = "no"
    await o.process("请画一张图并保存为 chart.svg")
    assert o.last_status == "rejected" and not o.client.log


async def test_read_only_dependency_and_generation_distinguish_inputs():
    Path("data.txt").write_text("demo init")
    plan = block(
        dict(
            plan="生成 guide.md",
            tasks=[
                dict(
                    id="read",
                    description="读取 data.txt，不做任何修改。",
                    tools_needed=["read_file"],
                ),
                dict(
                    id="write",
                    description="根据 data.txt 创建 guide.md，不要修改 data.txt。",
                    tools_needed=["write_file"],
                    depends_on=["read"],
                ),
            ],
        )
    )
    o = agent(
        plan,
        call("read_file", file_path="data.txt"),
        "demo init",
        part(1, "# demo init", True, "guide.md"),
        COMPLETE,
    )
    await o.process("只读 data.txt，生成 guide.md。不要修改 data.txt。")
    assert o.last_status == "complete"
    assert (
        Path("data.txt").read_text() == "demo init"
        and Path("guide.md").read_text() == "# demo init"
    )
    assert o._on_approve.await_count == 1


async def test_distinct_outputs_use_distinct_drafts():
    plan = block(
        dict(
            plan="生成 a.md 和 b.md",
            tasks=[
                dict(id="a", description="生成 a.md", tools_needed=["write_file"]),
                dict(
                    id="b", description="生成 b.md", tools_needed=["write_file"], depends_on=["a"]
                ),
            ],
        )
    )
    o = agent(plan, part(1, "A", True, "a.md"), part(1, "B", True, "b.md"), COMPLETE)
    await o.process("生成 a.md 和 b.md")
    assert o.last_status == "complete" and o._on_approve.await_count == 2
    assert Path("a.md").read_text() == "A" and Path("b.md").read_text() == "B"


async def test_protected_target_stops_before_any_mutation():
    Path("data.txt").write_text("original")
    o = agent(generate("data.txt"))
    await o.process("请参考 data.txt 生成文件，不要修改 data.txt")
    assert o.last_failure_code == "path_mismatch"
    assert not o._on_approve.await_count and Path("data.txt").read_text() == "original"


async def test_task_stopped_mid_draft_hides_raw_worker_error():
    o = durable(generate(), part(1, SVG), RuntimeError("private-test"))
    await o.process(REQUEST)
    assert o.last_failure_code == "worker_error" and not Path(NAME).exists()
    message = o.conversation[-1]["content"]
    assert "private-test" not in message and "/restore " in message


async def test_atomic_replace_respects_readonly_file():
    from deep_coder.tools.file_ops import WriteFileTool

    path = Path("protected.txt")
    path.write_text("original")
    path.chmod(0o444)
    try:
        result = await WriteFileTool().execute(file_path=str(path), content="replacement")
        assert not result.success and path.read_text() == "original"
    finally:
        path.chmod(0o644)


@pytest.mark.parametrize(
    "official,direct,disabled", [(True, True, True), (True, False, False), (False, True, False)]
)
async def test_direct_output_is_opt_in_on_official_endpoint_only(official, direct, disabled):
    config = Config(model=ModelConfig(api_key="test"))
    if not official:
        config.model.base_url = "https://example.invalid/v1"
    client = DeepSeekClient(config)

    async def stream():
        yield chunk("ok", "stop")

    create = AsyncMock(return_value=stream())
    client._client.chat.completions.create = create
    try:
        await client.collect_stream([], direct_output=direct)
        assert create.await_args.kwargs.get("extra_body") == (
            {"thinking": {"type": "disabled"}} if disabled else None
        )
    finally:
        await client.aclose()


async def test_input_without_explicit_output_does_not_force_overwrite():
    Path("source.py").write_text("def hello(): pass")
    o = agent(
        generate("test_source.py"), part(1, "import source", True, "test_source.py"), COMPLETE
    )
    await o.process("为 source.py 生成测试文件")
    assert o.last_status == "complete" and Path("source.py").read_text() == "def hello(): pass"
    assert Path("test_source.py").read_text() == "import source"


@pytest.mark.parametrize("filename", ["头像.svg", "avatar.svg", "assets/微笑.svg"])
async def test_generation_path_without_space_does_not_include_verb(filename):
    o = agent(part(1, SVG + BODY + END, True, filename), COMPLETE)
    await o.process(f"请绘制机器人，保存为{filename}")
    assert o.last_status == "complete" and Path(filename).exists()
