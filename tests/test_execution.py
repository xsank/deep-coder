"""Automation has no stdin approvals, and success needs independent evidence."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deep_coder import execution
from deep_coder.client import BudgetExceeded, UsageStats
from deep_coder.config import Config
from deep_coder.models import ModelRole
from deep_coder.reporting import history, metrics
from tests.test_agent_integration import COMPLETE, Script, call, one_task


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.chdir(root)

    def invoke(*replies, options=(), cfg=None, task="修复 sample.py", code=0, slow=False):
        cfg = cfg or Config()
        cfg.model.api_key = "fake-secret"
        script = Script(*replies)
        script.usage = UsageStats()
        script.aclose = AsyncMock()
        collect = script.collect_stream

        async def respond(*a, **kw):
            if slow:
                await asyncio.sleep(10)
            script.usage.record(ModelRole.FLASH, 101, 20, hits=6)
            return await collect(*a, **kw)

        script.collect_stream = respond
        monkeypatch.setattr(execution, "DeepSeekClient", lambda config: script)
        monkeypatch.setattr(Config, "load", lambda: cfg)
        args = ["exec", "--output", "json", *options]
        if task:
            args.append(task)
        assert execution.main(args) == code
        script.aclose.assert_awaited_once()
        data = json.loads(capsys.readouterr().out)
        assert data["exit_code"] == code
        return data

    return invoke


WRITE = call("write_file", file_path="sample.py", content="ok\n")
VERIFY = (
    "python -c \"from pathlib import Path; assert Path('sample.py').read_text().strip()=='ok'\""
)


def test_exec_report_and_restore(run, capsys):
    row = run(
        one_task("fix"),
        WRITE,
        "written",
        COMPLETE,
        options=["--verify", VERIFY, "--allow-write", "--mode", "economy"],
    )
    assert row["verified"] and row["reported"] and row["status"] == "completed"
    assert row["checkpoint_id"] and row["cost_cny"] > 0
    assert row["changes"] == dict(files=["sample.py"], files_modified=1, insertions=1, deletions=0)
    assert row["usage"]["flash_requests"] == 4
    assert row["model_strategy"] == "economy"
    again = run(options=["--resume", row["checkpoint_id"]], task=None)
    assert again["cached"] and not again["cost_cny"] and not again["history_saved"]
    assert again["rounds"] == row["rounds"] and row["rounds"][0]["file_issue"] is None
    assert len(history()) == 1
    assert "sample.py" not in json.dumps(history()) and "fake-secret" not in json.dumps(history())
    assert execution.main(["stats", "--days", "1", "--format", "json"]) == 0
    total = json.loads(capsys.readouterr().out)["total"]
    assert total["pass_rate"] == total["completion_rate"] == 1
    assert total["cny_per_completed"] == row["cost_cny"]
    assert execution.main(["stats", "--format", "markdown"]) == 0
    assert "economy" in capsys.readouterr().out


@pytest.mark.parametrize("policy", ["on-request", "auto", "always", "none"])
def test_no_implicit_unattended_grants(run, policy):
    opts = ["--allow-write"] if policy in ("always", "none") else []
    row = run(one_task("edit"), WRITE, options=opts, cfg=Config(approval_policy=policy), code=6)
    assert row["status"] == "approval_required"
    assert not Path("sample.py").exists()


def test_verification_does_not_grant_worker_shell(run):
    cmd = "python -c \"open('bad','w').close()\""
    row = run(one_task("x"), call("exec_shell", command=cmd), options=["--verify", cmd], code=6)
    assert not row["verified"] and not Path("bad").exists()


def test_execution_statuses_and_unknowns(run):
    unconfirmed = run(one_task("edit"), WRITE, "ok", COMPLETE, options=["--allow-write"], code=5)
    assert unconfirmed["verified"] is None and unconfirmed["reported"]
    assert metrics(history())["pass_rate"] is None
    assert run(BudgetExceeded("budget"), code=3)["status"] == "budget"
    assert run(options=["--timeout", "0.01"], slow=True, code=4)["status"] == "timeout"
    assert run(RuntimeError("fake-secret"), code=1)["status"] == "failed"
    failed = run(
        one_task("x"),
        "ok",
        COMPLETE,
        task="检查当前目录",
        options=["--verify", 'python -c "exit(1)"'],
        code=5,
    )
    assert failed["verified"] is False and not failed["reported"]
    stats = metrics(history())
    assert stats["timeouts"] == stats["budget_stops"] == 1
    assert stats["runs"] == 5 and stats["verified"] == 1 and stats["unverified"] == 4
    assert stats["pass_rate"] == 0


def test_budget_resume(run):
    data = run(
        one_task("fix"), WRITE, "ok", BudgetExceeded("paused"), options=["--allow-write"], code=3
    )
    assert data["checkpoint_id"]
    restored = run(
        COMPLETE, options=["--resume", data["checkpoint_id"], "--verify", VERIFY], task=None
    )
    assert restored["verified"] and restored["usage"]["requests"] == 1
    assert restored["checkpoint_id"] == data["checkpoint_id"]


def test_entrypoints(tmp_path, monkeypatch, capsys):
    from deep_coder import cli

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Config, "load", lambda: Config())
    monkeypatch.setattr(sys, "argv", ["deep-coder", "exec", "task", "--output", "json"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and json.loads(capsys.readouterr().out)["status"] == "config_error"
    monkeypatch.setattr(sys, "argv", ["deep-coder", "stats"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 0 and "暂无" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args",
    [
        ["exec"],
        ["exec", "text", "--resume", "id"],
        ["exec", "t", "--timeout", "nan"],
        ["exec", "t", "--budget", "-1"],
        ["stats", "--days", "0"],
    ],
)
def test_bad_options(args):
    with pytest.raises(SystemExit) as error:
        execution.main(args)
    assert error.value.code == 2


def test_cached_task_uses_new_verifier_without_inference(run):
    data = run(
        one_task("fix"), WRITE, "done", COMPLETE, options=["--verify", VERIFY, "--allow-write"]
    )
    cached = run(
        options=["--resume", data["checkpoint_id"], "--verify", 'python -c "exit(1)"'],
        task=None,
        code=5,
    )
    assert cached["cached"] and cached["verified"] is False and cached["cost_cny"] == 0
    assert cached["usage"]["requests"] == 0
    assert len(history()) == 1


def test_followup_labels_export_without_reviewer_text(run):
    more = json.dumps(
        {
            "status": "continue",
            "plan": "inspect",
            "reason_code": "tests",
            "reason": "private detail fake-secret",
            "tasks": [{"id": "read", "description": "读取 sample.py"}],
        }
    )
    row = run(
        one_task("fix"),
        WRITE,
        "written",
        more,
        call("read_file", file_path="sample.py"),
        "checked",
        COMPLETE,
        options=["--allow-write", "--verify", VERIFY],
    )
    assert row["followups"] == [
        dict(
            round=1,
            reason_code="tests",
            runtime_issue="none",
            progress="changed",
            task_count=1,
            decision="scheduled",
        )
    ]
    assert "private detail" not in json.dumps(row)
    assert "private detail" not in json.dumps(history())


def test_interactive_allow_rule_does_not_grant_unattended_shell(run):
    cfg = Config()
    cfg.shell_rules.allow = ["echo ok"]
    opts = ["--verify", "echo check"]
    cmd = call("exec_shell", command="echo ok")
    row = run(one_task("x"), cmd, options=opts, cfg=cfg, code=6)
    assert not row["reported"] and row["status"] == "approval_required"
    cfg = Config()
    cfg.shell_rules.ask = ["echo *"]
    row = run(one_task("x"), cmd, options=["--allow-shell"], cfg=cfg, code=6)
    assert row["status"] == "approval_required"


def test_exec_redacted_task_and_failure_counters(run, capsys):
    from tests.test_agent_integration import block

    secret = "opaque-caller"
    plan = block(dict(plan="更新", tasks=[dict(id=secret, description="修改 sample.py")]))
    row = run(
        plan, "未修改", COMPLETE, task="修复 sample.py 中的异常", options=["--allow-write"], code=5
    )
    assert row["failure_code"] == "no_write"
    assert row["rounds"][0]["failure_code"] == row["rounds"][0]["file_issue"] == "no_write"
    assert secret not in json.dumps(row["rounds"])
    assert row["task_outcomes"] == [
        dict(
            round=1,
            index=1,
            status="failed",
            failure_code="no_task_change",
            coverage=None,
            write_attempts=0,
            net_files=0,
        )
    ]
    assert secret not in json.dumps(row["task_outcomes"])
    assert secret not in json.dumps(history())
    assert execution.main(["stats", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["total"]["failure_reasons"] == {"no_write": 1}


def test_exec_recover_clipped_drawing_and_recheck(run):
    from deep_coder.client import OutputTruncated

    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 3 4">'
    target = "demo.svg"
    row = run(
        OutputTruncated(("write_file",)),
        call("write_file_part", file_path=target, index=1, content=svg, final=False),
        call(
            "write_file_part",
            file_path=target,
            index=2,
            content='<path d="M0 0L1 1"/></svg>',
            final=True,
        ),
        COMPLETE,
        task="请绘制一个图标并保存为 demo.svg",
        options=[
            "--allow-write",
            "--verify",
            "python -c \"import xml.etree.ElementTree as ET; ET.parse('demo.svg')\"",
        ],
    )
    assert row["verified"] and row["reported"]
    assert row["rounds"][0]["truncations"] == row["rounds"][0]["write_attempts"] == 1
    assert row["changes"]["files"] == [target]
    cached = run(task=None, options=["--resume", row["checkpoint_id"]])
    assert cached["cached"] and cached["rounds"] == row["rounds"] and cached["cost_cny"] == 0


def test_exec_generation_without_write_grant_stops_after_plan(run):
    from tests.test_generation import generate

    row = run(generate(), task="请绘制自包含的 SVG 肖像", code=6)
    assert row["usage"]["flash_requests"] == 1 and row["failure_code"] == "denied"
    assert row["changes"]["files"] == []


def test_explicit_metadata_query_needs_no_model_or_worker_shell(run):
    Path("report.csv").write_bytes(b"abc\n")
    question = "report.csv 保存在哪里？"
    row = run(task=question, code=5)
    assert str(Path("report.csv").resolve()) in row["message"]
    assert row["reported"] and row["verified"] is None and row["usage"]["requests"] == 0
    row = run(task=question, options=["--verify", 'python -c "print(1)"'])
    assert row["verified"] and row["usage"]["requests"] == 0 and row["cost_cny"] == 0
    cfg = Config()
    cfg.agent.auto_approve_reads = False
    row = run(task=question, cfg=cfg, code=6)
    assert not row["reported"] and "字节" not in row["message"]
