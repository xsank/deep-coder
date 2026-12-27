"""Interactive command preferences must never grant unattended execution."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deep_coder.config import Config, ShellRules
from tests.test_agent_integration import COMPLETE, call, one_task
from tests.test_task_runs import agent


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))


def test_user_rules_survive_project_config_and_save(tmp_path, monkeypatch):
    file = tmp_path / "config.toml"
    file.write_text('[shell_rules]\nallow=["git status"]\ndeny=["git push *"]\nask=["git *"]')
    cfg = Config()
    Config._apply_toml(cfg, file)
    file.write_text('[shell_rules]\nallow=["git push"]\ndeny=[]')
    Config._apply_toml(cfg, file, project=True)
    assert cfg.shell_rules.allow == ["git status"]
    assert cfg.shell_rules.decide("git push") == "deny"
    assert cfg.shell_rules.decide("git  push origin") == "deny"
    assert cfg.shell_rules.decide("git status") == "ask"
    cfg.save(local=True)
    assert "shell_rules" not in Path(".deep-coder/config.toml").read_text()
    monkeypatch.setattr("deep_coder.config.GLOBAL_CONFIG_DIR", tmp_path)
    cfg.save()
    cfg2 = Config()
    Config._apply_toml(cfg2, file)
    assert cfg2.shell_rules == cfg.shell_rules


@pytest.mark.parametrize(
    "command",
    [
        "echo *",
        "git status && echo test",
        "echo $HOME",
        "echo a\npwd",
        "echo `pwd`",
        "echo x > file",
    ],
)
def test_broad_automatic_grants_are_invalid(command):
    with pytest.raises(ValueError):
        ShellRules(allow=[command])


@pytest.mark.parametrize(
    "cmd,cwd,policy,expected",
    [
        ("echo ok", ".", "on-request", "allowed"),
        ("echo ok", "sub", "on-request", "ask"),
        ("echo ok", ".", "always", "ask"),
        ("echo ok && echo hi", ".", "on-request", "ask"),
        ("echo ask", ".", "auto", "ask"),
        ("echo never", ".", "auto", "deny"),
    ],
)
async def test_rules_control_worker_approval(cmd, cwd, policy, expected):
    Path("sub").mkdir()
    o = agent(one_task("inspect"), call("exec_shell", command=cmd, cwd=cwd), "result", COMPLETE)
    o.config.approval_policy = policy
    o.config.shell_rules = ShellRules(allow=["echo ok"], ask=["echo ask"], deny=["echo never"])
    o.set_approve_handler(AsyncMock(return_value=False))
    await o.process("执行简单检查")
    assert (o.last_status == "complete") == (expected == "allowed")
    assert o._on_approve.await_count == int(expected == "ask")
    assert o.last_denied == (expected != "allowed")


async def test_deny_applies_to_verifier_and_direct_dispatch():
    o = agent()
    o.config.approval_policy = "auto"
    o.config.agent.verify_command = "echo bad > result"
    o.config.shell_rules = ShellRules(deny=["echo bad *"])
    o.authorized_check = o.config.agent.verify_command
    with pytest.raises(PermissionError):
        await o.check_workspace()
    result = await o.tool_registry.dispatch(
        "exec_shell", json.dumps({"command": o.authorized_check})
    )
    assert not result.success and not Path("result").exists()


async def test_verify_allow_never_overrides_shell_switch():
    o = agent()
    o.config.agent.verify_command = "echo ok"
    o.config.shell_rules = ShellRules(allow=["echo ok"])
    assert (await o.check_workspace())[0]
    o._on_approve.assert_not_called()
    o.config.shell_allowed = False
    with pytest.raises(PermissionError):
        await o.check_workspace()
