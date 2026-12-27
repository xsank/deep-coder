import subprocess
from pathlib import Path

import pytest

from deep_coder.repo_map import RepositoryContext
from tests.test_agent_integration import COMPLETE, build, one_task


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    return RepositoryContext(tmp_path)


def test_related_symbols_imports_and_incremental_cache(repo):
    for i in range(30):
        Path(f"mod{i}.py").write_text(f"def unrelated{i}(): pass")
    Path("lib.py").write_text("class Client:\n    async def fetch(self): pass\n")
    Path("app.py").write_text("from lib import Client\n")
    first = repo.render("查找 fetch", False)
    assert "Client.fetch@2" in first and "app.py" in first
    assert len(first) <= 1800 and repo.parsed == 32
    repeated = repo.render("查找 fetch", False)
    assert len(repeated) <= 900
    assert len(repeated) < len(first) and repo.parsed == 0
    Path("mod12.py").write_text("def updated(): pass")
    Path("app.py").unlink()
    third = repo.render("查找 fetch", False)
    assert "Δ mod12.py" in third and "updated" in third
    assert repo.parsed == 1 and "app.py" not in third


def test_git_ignored_private_links_and_broken_source(repo):
    subprocess.run(["git", "init", "-q"], check=True)
    Path(".gitignore").write_text("ignored.py\n")
    Path("ignored.py").write_text("def secret(): pass")
    Path(".env.py").write_text("def secret(): pass")
    Path("alias.py").symlink_to("ignored.py")
    Path("app.py").write_text("def partial(\n")
    Path("script.ts").write_text("export function greet() {}")
    info = repo.render("greet", True)
    assert "greet@1" in info and "partial@1" in info
    assert all(name not in info for name in ["secret", "alias", "ignored", ".env"])
    for spec in ["../outside", ".env.py", "alias.py", "app.py:2-1", "app.py#unknown"]:
        with pytest.raises(ValueError):
            repo.command("add " + spec)


async def test_selections_sent_to_planner_and_worker_then_refreshed(repo):
    path = Path("file name.py")
    path.write_text("class A:\n    def test(self): return 42\n# omit\n")
    o = build(one_task("examine"), "result", COMPLETE)
    await o.workspace_command("/context", "add file name.py#A.test")
    await o.process("分析项目")
    for _, messages in o.client.log[:2]:
        assert "return 42" in messages[0]["content"] and "# omit" not in messages[0]["content"]
    path.write_text("class A:\n    def test(self): return 55\n")
    assert "return 55" in o.repo.selected()
    o.repo.command("remove file name.py#A.test")
    o.repo.command("add file name.py:1-1")
    assert "class A:" in o.repo.selected() and "return" not in o.repo.selected()
    path.unlink()
    path.symlink_to("/etc/hosts")
    assert "已不可用" in o.repo.selected()
    o.clear_history()
    assert not o.repo.selected()
