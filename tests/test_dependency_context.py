"""Ranking, inferred previews, dynamic budgets and end-of-request consistency."""

from pathlib import Path

import pytest

from deep_coder.agent.acceptance import _targets
from deep_coder.agent.prompt_context import context_allowance
from deep_coder.agent.task import Task
from deep_coder.client import UsageStats
from deep_coder.config import Config
from deep_coder.models import ModelRole
from deep_coder.repo_map import RepositoryContext
from tests.test_agent_integration import COMPLETE, block, call, one_task
from tests.test_task_runs import MORE, agent, durable, write


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    return RepositoryContext(tmp_path)


def test_graph_disambiguates_modules_and_tracks_second_hop(workspace):
    for pkg in ("api", "legacy"):
        Path(pkg).mkdir()
        Path(pkg, "core.py").write_text("def compute(): pass\n")
    Path("api/service.py").write_text("from .core import compute\n")
    Path("handler.py").write_text("import api.service\n")
    Path("entry.py").write_text("import handler\n")
    Path("wrong.py").write_text("from legacy.core import compute\n")
    result = workspace.render("修改 api/core.py", False)
    assert workspace.edges["api/service.py"] == {"api/core.py"}
    assert result.index("api/core.py") < result.index("api/service.py") < result.index("handler.py")
    assert all(p not in result for p in ("legacy/", "entry.py", "wrong.py"))
    graph = workspace.edges
    assert len(workspace.render("修改 api/core.py", False, budget=120)) <= 120
    assert graph is workspace.edges and not workspace.parsed
    Path("api/service.py").write_text("from legacy.core import compute\n")
    assert "handler.py" not in workspace.render("修改 api/core.py", False)
    assert workspace.parsed == 1
    Path("legacy/core.py").unlink()
    workspace.refresh(False)
    assert not workspace.edges["api/service.py"]


def test_relative_ts_cycle_and_ambiguous_symbols(workspace):
    Path("one.ts").write_text("import {b} from './two';\nexport function a() {}")
    Path("two.ts").write_text("import {a} from './one';\nexport function b() {}")
    Path("side.ts").write_text("export function a() {}")
    workspace.render("分析 one.ts", False)
    assert workspace.edges["two.ts"] == {"one.ts"}
    assert workspace.locate("修复 a") is None
    assert workspace.locate("修改 one.ts") is None


def test_automatic_context_adapts_to_model_budget_and_holds():
    cfg = Config()
    stats = UsageStats(budget_cny=1.0)

    def available():
        return context_allowance(cfg, stats, ModelRole.FLASH, [])

    assert available() == 8000
    with stats.protect_review(0.999):
        assert 0 < available() < 8000
        assert context_allowance(cfg, stats, ModelRole.PRO, []) < available()
    cfg.model.context_limit = 4096
    assert 0 < available() <= 1024
    long_prompt = [{"role": "user", "content": "已有对话" * 2000}]
    assert context_allowance(cfg, None, ModelRole.FLASH, long_prompt) == 0


@pytest.mark.parametrize("mode", ["auto", "manual", "ambiguous", "other_target"])
async def test_infer_source_only_from_user_symbol_after_approval(mode):
    src = "def normalize_handle(value):\n    return value.strip()\n\nprivate_note = 42\n"
    Path("normalize.py").write_text(src)
    if mode == "ambiguous":
        Path("other.py").write_text(src)
    task = "修改 other.py" if mode == "other_target" else "修改 normalize_handle"
    plan = block({"plan": "修改", "tasks": [{"id": "a", "description": task}]})
    o = agent(plan, write(src.replace("strip()", "lower()"), "normalize.py"), "updated", COMPLETE)
    if mode == "manual":
        o.config.agent.auto_approve_reads = False
    await o.process("请修复 normalize_handle 的实现")
    planner = o.client.log[0][1][0]["content"]
    worker = o.client.log[1][1][0]["content"]
    assert "normalize.py" in planner and "return value.strip()" not in planner
    assert ("return value.strip()" in worker) == (mode == "auto")
    assert "private_note" not in worker
    o._on_approve.assert_awaited_once()


async def test_request_target_cannot_be_substituted_with_reference():
    Path("ref.py").write_text("a=0")
    o = agent(one_task("x"), write("a=1", "ref.py"), "ok", COMPLETE)
    await o.process("参考 ref.py 修改 api.py")
    assert o.last_status == "unverified" and "api.py" in o.conversation[-1]["content"]


async def test_approved_edit_targets_survive_followup_and_restore():
    plan = block({"plan": "修改", "tasks": [{"id": "a", "description": "修改 `a.py` 和 `b.py`"}]})
    o = durable(
        plan,
        write("value=1", "a.py"),
        "ok",
        MORE,
        call("read_file", file_path="a.py"),
        "ok",
        RuntimeError("pause"),
    )
    with pytest.raises(RuntimeError):
        await o.process("修改两个模块")
    restored = durable(COMPLETE)
    await restored.workspace_command("/restore", "")
    assert restored.last_status == "unverified"
    assert "b.py" in restored.conversation[-1]["content"]


@pytest.mark.parametrize("action", ["missing", "updated", "alias", "wrong_module", "syntax"])
async def test_caller_left_behind_by_a_rename(action):
    Path("lib").mkdir()
    Path("lib/util.py").write_text("def clean(v): return v\n")
    origin = "from .util import clean as f\n"
    Path("lib/app.py").write_text(origin if action != "wrong_module" else "from other import clean")
    target = "def normalize(v): return v\n"
    if action == "alias":
        target += "clean = normalize\n"
    calls = [write(target, "lib/util.py")]
    if action in ("updated", "syntax"):
        calls.append(
            write("from .util import normalize as f" if action == "updated" else "f(", "lib/app.py")
        )
    o = agent(one_task("a"), *calls, "ok", COMPLETE)
    await o.process("请重命名 clean 并更新调用方")
    if action in ("missing", "syntax"):
        assert o.last_status == "unverified"
        assert "lib/app.py" in o.conversation[-1]["content"]
    else:
        assert o.last_status == "complete"


@pytest.mark.parametrize("mode", ["broken", "renamed", "reexport", "unrelated"])
async def test_ts_named_imports_and_reexports(mode):
    Path("lib").mkdir()
    Path("lib/keys.ts").write_text("export function parseKey(s:string) {return s;}")
    caller = "import {parseKey as parse} from './keys.js';"
    Path("lib/view.ts").write_text(
        caller if mode != "unrelated" else caller.replace("./keys", "./legacy")
    )
    new = "export function normalizeKey(s:string) {return s;}"
    if mode == "reexport":
        new += "\nexport { normalizeKey as parseKey };"
    edits = [write(new, "lib/keys.ts")]
    if mode == "renamed":
        edits.append(write(caller.replace("parseKey", "normalizeKey"), "lib/view.ts"))
    o = agent(one_task("a"), *edits, "updated", COMPLETE)
    await o.process("请重命名 parseKey 并更新调用方")
    assert (o.last_status == "complete") == (mode != "broken")
    if mode == "broken":
        assert "lib/view.ts" in o.conversation[-1]["content"]


def test_dynamic_map_budget_never_truncates_manual_selections(workspace):
    Path("book.py").write_text("class Index:\n    def build_graph(self): pass")
    workspace.command("add book.py#Index.build_graph")
    assert not workspace.render("build graph", False, budget=4)
    assert "def build_graph" in workspace.selected()
    assert workspace.locate("build graph") is None
    assert workspace.locate("buildGraph") == ("book.py", "Index.build_graph")


@pytest.mark.parametrize(
    "request_text",
    [
        "修改 a.py，不要修改 b.py 和 c.py",
        "不要修改 b.py，更新 a.py，参照 c.py",
        "Modify a.py, do not edit b.py and c.py",
        "Don't update b.py, fix a.py",
    ],
)
def test_negated_edit_is_not_a_required_target(request_text):
    assert _targets(request_text) == ({Path("a.py")}, True)


def test_chinese_hints_and_import_popularity_rank_only_the_map(workspace):
    for i in range(20):
        Path(f"a{i}.py").write_text("import common\ndef run(): pass")
    Path("common.py").write_text("class Service: pass")
    Path("web.py").write_text("def loadUserPage(): pass")
    broad = workspace.render("熟悉项目", False)
    assert broad.splitlines()[1].startswith("common.py") and len(broad) <= 1200
    hint = "修复用户列表的分页问题"
    assert workspace.render(hint, False).splitlines()[1].startswith("web.py")
    assert workspace.locate(hint) is None
    assert workspace.render(hint + " 修改 common.py", False).splitlines()[1].startswith("common.py")


async def test_dynamic_read_keeps_key_lines_and_collapses_duplicate_as_budget_shrinks():
    Path("module.py").write_text(
        "# filler line\n" * 500 + "def findTarget(): return 5\n" + "# more\n" * 500
    )
    read = call("read_file", file_path="module.py")
    full = call("read_file", file_path="module.py", offset=0, limit=1001)
    o = agent(read, read, full, "done")
    o.config.model.context_limit = 12000
    await o.worker.execute(Task("a", "修改 findTarget", requires_change=True))
    first = o.client.log[1][1][-1]["content"]
    second = o.client.log[2][1]
    assert "501\tdef findTarget" in first and "501\tdef findTarget" in second[-1]["content"]
    assert len(second[-1]["content"]) < len(first) <= 3000
    assert "重复读取" in second[-3]["content"]
    assert len(o.client.log[3][1][-1]["content"]) > 8000


def test_named_caller_outranks_partial_word_matches_in_tight_context(workspace):
    Path("core.py").write_text("def validate_changes(): pass\ndef other(): pass")
    Path("z_entry.py").write_text("from core import validate_changes as check")
    for i in range(20):
        Path(f"a{i}.py").write_text("from core import other\ndef check_changes(): pass")
    rows = workspace.render("修复 validate_changes", False, budget=180).splitlines()
    assert rows[1].startswith("core.py") and rows[2].startswith("z_entry.py")
