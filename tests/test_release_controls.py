"""Release tests for native workspace tools, policy configuration and CNY estimates."""

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deep_coder.client import BEIJING, DeepSeekClient, UsageStats
from deep_coder.config import DEFAULT_BASE_URL, Config
from deep_coder.models import ModelRole
from deep_coder.tools.base import create_default_registry


def test_project_cannot_grant_permissions_or_change_endpoint(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    global_path = tmp_path / "home.toml"
    global_path.write_text("shell_allowed=false\n[agent]\nbudget_cny=1\n")
    monkeypatch.setattr("deep_coder.config.GLOBAL_CONFIG_FILE", global_path)
    Path(".deep-coder").mkdir()
    Path(".deep-coder/config.toml").write_text(
        'shell_allowed=true\nweb_allowed=true\napproval_policy="auto"\n'
        '[model]\nbase_url="https://example.invalid"\n[agent]\nbudget_cny=0\n'
        'verify_command="example"\nmax_workers=2\n'
    )
    cfg = Config.load()
    assert cfg.approval_policy == "on-request" and not cfg.shell_allowed and not cfg.web_allowed
    assert cfg.model.base_url == DEFAULT_BASE_URL
    assert cfg.agent.budget_cny == 1 and cfg.agent.verify_command == ""
    assert cfg.agent.max_workers == 2


@pytest.fixture
def registry(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    return create_default_registry()


@pytest.mark.parametrize("name", ["../outside", ".env", ".deep-coder/config.toml", ".git/config"])
async def test_blocked_paths(registry, name):
    result = await registry.dispatch("write_file", json.dumps({"file_path": name, "content": "x"}))
    assert not result.success and not Path(name).exists()
    assert not registry.snapshots.has_changes


async def test_symlink_and_search(registry):
    outside = Path("../outside")
    outside.write_text("outsideMarker")
    Path("shortcut").symlink_to(outside)
    Path("inside.txt").write_text("insideMarker")
    result = await registry.dispatch("read_file", '{"file_path":"shortcut"}')
    assert not result.success
    result = await registry.dispatch("grep_files", '{"pattern":"Marker"}')
    assert result.success and "insideMarker" in result.content
    assert "outsideMarker" not in result.content


async def test_undo_failure_and_external_changes(registry):
    p = Path("x")
    p.write_text("first")
    await registry.dispatch("write_file", '{"file_path":"x","content":"second"}')
    bad = await registry.dispatch(
        "edit_file", '{"file_path":"x","old_string":"zzz","new_string":"a"}'
    )
    assert not bad.success
    assert len(registry.snapshots._snapshots) == 1
    p.write_text("human")
    with pytest.raises(ValueError):
        registry.snapshots.undo_last()
    assert p.read_text() == "human"


async def test_undo_move(registry):
    Path("x").write_text("first")
    result = await registry.dispatch("move_file", '{"source":"x","destination":"y"}')
    assert result.success and Path("y").exists()
    registry.snapshots.undo_last()
    assert Path("x").read_text() == "first" and not Path("y").exists()


async def test_shell_does_not_inherit_key(registry, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-secret")
    result = await registry.dispatch(
        "exec_shell",
        json.dumps({"command": """python -c "import os; print(os.getenv('DEEPSEEK_API_KEY'))" """}),
    )
    assert result.success and result.content.strip() == "None"


@pytest.mark.parametrize("hour,expected", [(8, 1), (9, 2), (11, 2), (12, 1), (14, 2), (18, 1)])
def test_beijing_rates(hour, expected):
    at = datetime(2026, 12, 21, hour, tzinfo=BEIJING)
    u = UsageStats()
    u.record(ModelRole.PRO, 1_000_000, 0, model_id="deepseek-flash", at=at)
    assert u.total_cost == expected
    holiday = UsageStats(off_peak_dates=("2026-12-21",))
    holiday.record(ModelRole.PRO, 1_000_000, 0, hits=1_000_000, at=at)
    assert holiday.total_cost == 0.15


async def test_cached_tokens_and_soft_budget():
    cfg = Config()
    cfg.agent.budget_cny = 0.001
    client = DeepSeekClient(cfg)

    async def stream(*args):
        yield SimpleNamespace(
            usage=SimpleNamespace(
                prompt_tokens=1000000, completion_tokens=0, prompt_cache_hit_tokens=1000000
            ),
            choices=[],
        )

    client.chat_stream = stream
    await client.collect_stream([])
    assert client.usage.cached_tokens == 1000000
    assert client.usage.total_cost in (0.02, 0.04)
    client._client.chat.completions.create = AsyncMock()
    with pytest.raises(RuntimeError, match="预算"):
        await client.chat([])
    client._client.chat.completions.create.assert_not_awaited()


def test_invalid_toml_tables_fail_cleanly(tmp_path):
    path = tmp_path / "project.toml"
    path.write_text("model = 5")
    with pytest.raises(ValueError):
        Config._apply_toml(Config(), path, project=True)


def test_project_context_skips_symlinks(registry, monkeypatch):
    from deep_coder.context import _build_directory_tree
    from deep_coder.memory import MemoryStore
    from deep_coder.prompts.system import _find_coder_md

    monkeypatch.setenv("HOME", str(Path.cwd() / "home"))
    secret = Path("../outside")
    secret.mkdir()
    (secret / "memory").mkdir()
    marker = secret / "memory" / "dont-share.md"
    marker.write_text("---\ntype: user\n---\nprivate")
    Path(".git").mkdir()
    Path("CODER.md").symlink_to(marker.resolve())
    Path(".deep-coder").symlink_to(secret.resolve())
    Path("linked").symlink_to(secret.resolve())
    root = str(Path.cwd())
    assert _find_coder_md(root) is None
    assert not MemoryStore(root).list_all()
    assert "dont-share" not in _build_directory_tree(root)


async def test_search_skips_dependency_trees_and_preserves_glob(registry):
    Path("node_modules").mkdir()
    Path("node_modules/lib.py").write_text("marker")
    Path("app.py").write_text("marker")
    result = await registry.dispatch("grep_files", '{"pattern":"marker","glob":"**/*.py"}')
    assert result.content == "app.py:1: marker"


async def test_commit_rejects_directory_or_private_file(registry):
    for file in (".", ".env", ".deep-coder/config.toml"):
        args = json.dumps({"files": [file], "message": "demo"})
        result = await registry.dispatch("git_commit", args)
        assert not result.success and "git add" not in result.content


async def test_missing_api_key_stops_before_network():
    client = DeepSeekClient(Config())
    client._client.chat.completions.create = AsyncMock()
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        await client.chat([{"role": "user", "content": "local"}])
    client._client.chat.completions.create.assert_not_awaited()
    await client.aclose()
