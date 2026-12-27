"""Request intent, scoped tool dispatch and evidence-backed answers across the CLI/IDE core."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deep_coder.agent.acceptance import edit_requested
from deep_coder.agent.contracts import Contract
from deep_coder.agent.lookup import lookup_name
from deep_coder.agent.routing import choose_route, needs_pro_review
from deep_coder.agent.task import Plan, Task
from deep_coder.tools.base import ToolResult
from scripts.replay_acceptance import PROBES, replay
from tests.test_agent_integration import COMPLETE, block, call
from tests.test_task_runs import durable, write


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.mark.parametrize("probe", PROBES)
async def test_paired_acceptance(probe):
    assert await replay(probe)


def plan(desc, *tools, purpose=""):
    return block(
        dict(plan=desc, tasks=[dict(id="a", description=desc, tools_needed=tools, purpose=purpose)])
    )


@pytest.mark.parametrize(
    "text",
    [
        "禁止修改、移动或删除任何文件",
        "请给出修改时间",
        "说明其实现方式",
        "给出实现位置",
        "do not modify or delete",
        "Find the last update time",
    ],
)
def test_constraints_are_not_goals(text):
    assert not edit_requested(text)
    p = Plan(text, [Task("a", text, ["glob_files"])])
    assert not needs_pro_review(p)
    p.tasks[0].used_tools.add("delete_file")
    assert needs_pro_review(p)


@pytest.mark.parametrize(
    "question",
    [
        "report.csv 保存在哪儿了",
        "report.csv 生成到哪个目录了？",
        "report.csv 多大？",
        "请问 report.csv 的修改时间",
        "Where is report.csv?",
        "out/report.csv 是否存在？",
    ],
)
async def test_local_lookup(question):
    p = Path("out/report.csv")
    p.parent.mkdir()
    p.write_bytes(b"abc")
    o = durable()
    await o.process(question)
    run = o.checkpoints.load("")
    assert run.status == "complete" and str(p.resolve()) in run.message
    assert "3 字节" in run.message and "修改时间" in run.message
    assert not o.client.log and not run.required and not run.files
    assert run.plan.tasks[0].observations[0].tool == "glob_files"
    assert not o._on_approve.await_count


async def test_disambiguation_not_found_and_user_policy():
    for name in ["a", "b", ".deep-coder"]:
        Path(name).mkdir()
        Path(name, "one.txt").write_text(name)
    o = durable()
    await o.process("one.txt 在哪儿？")
    answer = o.conversation[-1]["content"]
    assert all(str(Path(name, "one.txt").resolve()) in answer for name in ["a", "b"])
    assert ".deep-coder" not in answer
    await o.process("gone.txt 在哪儿？")
    assert "未找到" in o.conversation[-1]["content"]
    o.config.agent.auto_approve_reads = False
    o._on_approve.return_value = False
    await o.process("one.txt 在哪儿？")
    assert o.last_denied and o._on_approve.await_count == 1
    assert not o.client.log and "字节" not in o.conversation[-1]["content"]


@pytest.mark.parametrize("target", ["../outside.txt", ".deep-coder/private.txt", "link.txt"])
async def test_lookup_does_not_expose_protected_paths(target):
    Path("file.txt").write_text("secret")
    Path("link.txt").symlink_to(Path("file.txt"))
    o = durable()
    await o.process(target + " 在哪里？")
    assert o.last_status != "complete" and not o.client.log
    assert "字节" not in o.conversation[-1]["content"]


async def test_followup_rechecks_previous_output():
    o = durable(plan("修改 sample.py", "write_file"), write("abc"), "done", COMPLETE)
    await o.process("请修改 sample.py")
    n = len(o.client.log)
    Path("sample.py").write_bytes(b"abcd")
    await o.process("刚刚生成的文件保存在哪儿了")
    assert "4 字节" in o.conversation[-1]["content"]
    Path("sample.py").unlink()
    await o.process("上次生成的文件在哪里")
    assert "未找到" in o.conversation[-1]["content"] and len(o.client.log) == n


@pytest.mark.parametrize(
    "text",
    [
        "report.csv 保存在哪儿了，然后删除它",
        "请修改 file.txt 并说明文件大小",
        "请查询 a.txt 和 b.txt 的绝对路径",
        "where is test.py and what does it do?",
    ],
)
def test_no_partial_shortcut(text):
    assert not lookup_name(text)


@pytest.mark.parametrize("name", ["write_file", "exec_shell"])
async def test_planner_cannot_widen_query_scope(name):
    action = write("bad") if name == "write_file" else call("exec_shell", command="echo hi")
    o = durable(plan("禁止删除，请解释实现方式", name, purpose="edit"), action)
    o.config.approval_policy = "auto"
    await o.process("只读分析这里的实现方式，禁止修改或删除文件")
    assert o.last_denied and not Path("sample.py").exists()
    assert not o._on_approve.await_count and len(o.client.log) == 2


def test_mixed_contract_assigns_writes_to_the_responsible_node():
    q = "先定位问题，然后修复 sample.py，再运行测试。禁止修改测试文件"
    tasks = [
        Task("read", "给出实现位置", ["grep_files"]),
        Task("edit", "修复 sample.py", ["edit_file"]),
        Task("verify", "运行测试，禁止修改", ["exec_shell"]),
    ]
    contract = Contract.resolve(q, choose_route(q, "auto"))
    assert contract.bind(Plan(q, tasks))
    assert [t.requires_change for t in tasks] == [False, True, False]
    assert [t.goal for t in tasks] == ["query", "edit", "verify"]
    assert all("write_file" not in t.allowed_tools for t in (tasks[0], tasks[2]))


async def test_verify_requires_execution_and_preserves_exit_code(monkeypatch):
    check = plan("运行测试，禁止修改文件", "exec_shell")
    result = ToolResult.error("1 failed")
    result.metadata = {"exit_code": 1}
    o = durable(check, call("exec_shell", command="pytest"), "成功", COMPLETE)
    monkeypatch.setattr(
        o.tool_registry.get("exec_shell"), "execute", AsyncMock(return_value=result)
    )
    await o.process("运行测试，不要修改文件")
    assert o.last_status != "complete"
    task = o.checkpoints.load("").plan.tasks[0]
    assert task.observations[0].exit_code == 1 and not task.changed_files
    assert "1 failed" in o.client.log[-1][1][-1]["content"]
    assert len(o.client.log) == 4


async def test_verify_cannot_pass_using_file_read_alone():
    Path("sample.py").write_text("code")
    o = durable(
        plan("读取 sample.py", "read_file"),
        call("read_file", file_path="sample.py"),
        "通过",
        COMPLETE,
    )
    await o.process("跑一下测试")
    assert o.last_status != "complete" and "缺少" in o.conversation[-1]["content"]


def test_runtime_only_fields_ignored():
    d = {
        "id": "t",
        "description": "d",
        "goal": "lookup",
        "observations": ["invented"],
        "allowed_tools": ["exec_shell"],
        "requires_change": True,
    }
    t = Task.from_dict(json.loads(json.dumps(d)))
    assert not t.observations and not t.goal and t.allowed_tools is None and not t.requires_change


@pytest.mark.parametrize(
    "answer, expected", [("out/report.csv", "complete"), ("missing/report.csv", "unverified")]
)
async def test_planned_query_answer_needs_actual_paths(answer, expected):
    Path("out").mkdir()
    Path("out/report.csv").write_text("a")
    o = durable(
        plan("返回文件路径。禁止修改、移动或删除任何文件。", "glob_files"),
        call("glob_files", pattern="**/report.csv"),
        answer,
        block({"status": "complete"}) + "\n" + answer,
    )
    await o.process("在项目内确认 report.csv 保存在哪里，不要修改文件")
    assert o.last_status == expected
    assert "out/report.csv" in o.client.log[-1][1][-1]["content"]
    assert all(role.value == "flash" for role, _ in o.client.log)
    assert not o.checkpoints.load("").required


async def test_plan_read_then_fix_creation_logic_not_protected():
    p = plan("读取 sample.py，修复生成内容的函数，不创建其他文件", "read_file", "edit_file")
    o = durable(p, write(), "改动已保存。", COMPLETE)
    await o.process("修复 sample.py 中的格式错误")
    assert o.last_status == "complete"
    p = plan("禁止修改 sample.py", "edit_file")
    o = durable(p, write("different"), "完成", COMPLETE)
    await o.process("修复 sample.py 中的格式错误")
    assert o.last_status != "complete" and o.last_failure_code == "protected_target"


async def test_disjoint_named_targets_scoped_before_approval():
    p = block(
        {
            "plan": "各修一个模块",
            "tasks": [
                {"id": "a", "description": "修改 one.py", "tools_needed": ["edit_file"]},
                {
                    "id": "b",
                    "description": "修改 two.py",
                    "tools_needed": ["edit_file"],
                    "depends_on": ["a"],
                },
            ],
        }
    )
    o = durable(p, write("mistake", "two.py"))
    await o.process("请修改 one.py 和 two.py")
    assert o.last_denied and not Path("two.py").exists()
    assert not o._on_approve.await_count


async def test_nonadaptive_review_retry_is_format_only():
    o = durable(plan("修改 sample.py", "write_file"), write(), "ok", "{", COMPLETE)
    o.config.agent.routing_mode = "economy"
    await o.process("修复 sample.py")
    assert o.last_status == "complete" and o.last_review_repairs == 1
    assert o._on_approve.await_count == 1
    assert all(role.value == "flash" for role, _ in o.client.log)


@pytest.mark.parametrize("read_granted", [True, False])
async def test_related_state_excerpt_respects_authorization(read_granted):
    source = """class Cache:
    def put(self, name):
        self.values[name] = 1

    def clear(self):
        self.values.clear()
"""
    Path("sample.py").write_text(source)
    o = durable(
        plan("修改 sample.py", "edit_file"), write(source.replace("= 1", "= 2")), "ok", COMPLETE
    )
    o.config.agent.auto_approve_reads = read_granted
    await o.process("修改 sample.py 中的默认值")
    assert o.last_status == "complete"
    prompt = o.client.log[-1][1][-1]["content"]
    assert ("Cache.clear" in prompt) == read_granted
    assert "+        self.values[name] = 2" in prompt


def test_state_excerpt_bounds_and_skip_broken_or_unrelated():
    from deep_coder.agent.evidence import state_context

    patch = "- self.values.pop(key)"
    assert not state_context("broken !!!", patch)
    assert not state_context("a = 1", patch)
    assert not state_context("x" * 129_000, patch)


async def test_ide_local_query_keeps_approval_and_reports_current_path():
    from deep_coder.config import Config
    from deep_coder.server import DeepCoderServer
    from tests.test_agent_integration import Script
    from tests.test_routing import running_ide

    path = Path("notice.md")
    path.write_bytes(b"news")
    server = DeepCoderServer(Config())
    client = Script()
    server._client.collect_stream = client.collect_stream
    async with running_ide(server) as connection, connection.ws_connect("/ws") as ws:
        await ws.send_json({"type": "chat", "message": "notice.md 保存在哪儿了"})
        event = await ws.receive_json(timeout=2)
        assert event["type"] == "plan_approval"
        await ws.send_json({"type": "plan_approval_response", "id": event["id"], "decision": "yes"})
        output = []
        while True:
            event = await ws.receive_json(timeout=2)
            assert event["type"] not in ("error", "approval", "diff")
            if event["type"] == "token":
                output.append(event["content"])
            if event["type"] == "done":
                break
        assert str(path.resolve()) in "".join(output)
        assert not client.log
