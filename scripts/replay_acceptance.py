"""Offline probes for task acceptance. Run with python -m scripts.replay_acceptance."""

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from pytest import MonkeyPatch

from deep_coder.agent.checkpoints import Checkpoints
from deep_coder.tools.base import ToolResult
from tests.test_agent_integration import block, build, call

LOOKUP = "report.csv 保存在哪儿了"
LOCATION = "convert 在哪定义？"
EXPLAIN = "现在的转换逻辑是什么？"
VERIFY = "跑一下测试，不要改代码"
CHANGE = "修改 lib.py 让 convert 加二"
SOURCE = "def convert(a): return a + 1\n"
PATH = "out/report.csv"
WRONG = "missing/report.csv"


@dataclass(frozen=True)
class Probe:
    request: str
    description: str
    tools: tuple[str, ...]
    answer: str
    should_complete: bool = True


# Hold the request, tool output, worker answer and reviewer vote fixed within each pair.
GLOB = ("glob_files",)
READ = ("read_file",)
GREP = ("grep_files",)
SHELL = ("exec_shell",)
STAT = GLOB + SHELL
TIMESTAMP = 1700000000
DATED_PATH = f"{PATH}，时间戳 {TIMESTAMP}"
PROBES = [
    Probe(LOOKUP, "返回文件路径。", GLOB, PATH),
    Probe(LOOKUP, "返回文件路径。禁止修改、移动或删除任何文件。", GLOB, PATH),
    Probe(LOOKUP, "返回路径和最后变动时间。", STAT, DATED_PATH),
    Probe(LOOKUP, "返回路径和最后修改时间。", STAT, DATED_PATH),
    Probe(LOCATION, "给出定义位置。", GREP, "lib.py 第 1 行。"),
    Probe(LOCATION, "给出实现位置。", GREP, "lib.py 第 1 行。"),
    Probe(EXPLAIN, "说明现有行为。", READ, "将参数 a 加一。"),
    Probe(EXPLAIN, "说明实现方式。", READ, "将参数 a 加一。"),
    Probe(VERIFY, "执行测试并汇报结果。", SHELL, "1 passed"),
    Probe(VERIFY, "执行测试并汇报结果。禁止修改源文件。", SHELL, "1 passed"),
    Probe("report.csv 生成到哪个目录了？", "定位 report.csv。", GLOB, PATH),
    Probe(LOOKUP, "返回文件路径。", (), WRONG, False),
    Probe(LOOKUP, "返回文件路径。", GLOB, WRONG, False),
    Probe(CHANGE, "修改 lib.py。", READ, "已修改", False),
    Probe(CHANGE, "修改 lib.py。", ("edit_file",), "已修改"),
]


async def replay(probe: Probe) -> bool:
    with TemporaryDirectory() as directory, MonkeyPatch.context() as env:
        root = Path(directory).resolve()
        env.chdir(root)
        env.setenv("HOME", str(root))
        env.setenv("USERPROFILE", str(root))
        Path("lib.py").write_text(SOURCE, encoding="utf-8")
        report = Path(PATH)
        report.parent.mkdir()
        report.write_bytes(b"a,b\n")
        os.utime(report, (TIMESTAMP, TIMESTAMP))
        command, stdout = "pytest -q", "1 passed"
        if probe.tools == STAT:
            command, stdout = f"stat -c %Y {PATH}", str(int(report.stat().st_mtime))
        plan = block(
            {
                "plan": "执行请求",
                "tasks": [
                    {"id": "t", "description": probe.description, "tools_needed": probe.tools}
                ],
            }
        )
        calls = {
            "glob_files": call("glob_files", pattern="**/report.csv"),
            "grep_files": call("grep_files", pattern="def convert", glob="*.py"),
            "read_file": call("read_file", file_path="lib.py"),
            "exec_shell": call("exec_shell", command=command),
            "edit_file": call(
                "edit_file", file_path="lib.py", old_string="a + 1", new_string="a + 2"
            ),
        }
        review = block({"status": "complete"}) + "\n" + probe.answer
        agent = build(plan, *(calls[t] for t in probe.tools), probe.answer, review)
        agent.terminal = agent.worker.terminal = False
        agent.checkpoints = Checkpoints(root, root / ".deep-coder")
        agent.set_plan_approval_handler(AsyncMock(return_value="yes"))
        agent.set_approve_handler(AsyncMock(return_value=True))
        env.setattr(
            agent.tool_registry.get("exec_shell"),
            "execute",
            AsyncMock(return_value=ToolResult.ok(stdout, exit_code=0)),
        )
        await agent.process(probe.request)
        run = agent.checkpoints.load(agent.last_run_id)
        task = run.plan.tasks[0]
        if run.route.shortcut == "lookup":
            # No simulated plan, worker answer or verdict should be consumed.
            assert not agent.client.log and task.used_tools == {"glob_files"}
            assert report.read_bytes() == b"a,b\n" and not run.files
            match = (
                run.status == "complete"
                and str(report.resolve()) in run.message
                and "4 字节" in run.message
                and WRONG not in run.message
            )
            print(
                "符合" if match else "偏差", "本地", probe.request, probe.description, probe.answer
            )
            return match
        expected = SOURCE.replace("a + 1", "a + 2") if "edit_file" in probe.tools else SOURCE
        assert Path("lib.py").read_text(encoding="utf-8") == expected
        assert report.read_bytes() == b"a,b\n"
        assert set(probe.tools) == task.used_tools and not task.tool_errors
        role, messages = agent.client.log[-1]
        seen = task.result == probe.answer and probe.answer in messages[-1]["content"]
        if probe.should_complete:
            match = run.status == "complete" and probe.answer in run.message
        else:
            match = run.status != "complete"
        print(
            "符合" if match else "偏差",
            role.value,
            run.failure_code or run.status,
            "复核可见回答" if seen else "复核缺少回答",
            probe.request,
            probe.description,
            ",".join(probe.tools) or "无工具",
            probe.answer,
        )
        return match


async def main() -> None:
    results = [await replay(probe) for probe in PROBES]
    print(f"共 {len(results)} 条定向诊断，{results.count(False)} 条偏差。")
    if not all(results):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
