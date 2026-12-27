"""Exercise durable batch accounting and re-grading without credentials or network."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from benchmarks import batch, compare, patches, regressions
from deep_coder.config import Config
from deep_coder.execution import main as execute


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    cfg = Config()
    cfg.model.api_key = "private-sentinel"
    monkeypatch.setattr(Config, "load", lambda: cfg)
    monkeypatch.setattr(
        compare, "ProcessPoolExecutor", lambda count, **kw: ThreadPoolExecutor(count)
    )

    def invoke(*args, code=0):
        result = compare.main(["--runs-dir", str(tmp_path), *args])
        out = capsys.readouterr()
        assert result == code, out
        assert cfg.model.api_key not in out.out + out.err
        assert all(
            b"private-sentinel" not in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
        )
        return json.loads(out.out)

    return invoke


def test_dry_run_never_calls_model_or_creates_run(tmp_path, run):
    data = run("--live", "--budget", "0.1", "--total-budget", "1", "--dry-run")
    assert data["pending"] == data["total"] == 15
    assert data["pending_ceiling_cny"] == 1.5
    assert data["remaining_cny"] == 1
    assert not list(tmp_path.iterdir())


def test_live_parallel_budget_resume_and_cache(tmp_path, run, monkeypatch):
    calls = []

    def fake(job):
        case, variant, repeat, args = job
        calls.append((case, variant))
        time.sleep(0.01)
        return dict(
            case=case,
            variant=variant,
            repeat=repeat,
            seconds=1,
            cost_cny=0.08,
            reported=False,
            error=None,
        ), ""

    monkeypatch.setattr(compare, "_run_one", fake)
    opts = ["--live", "--cache", "--budget", "0.1", "--variants", "auto", "--jobs", "3"]
    r = run(*opts, "--run-id", "paid", "--total-budget", "0.2", code=3)
    assert len(calls) == 2 and r["pending"] == 1 and r["spent_cny"] == 0.16
    assert r["new_cost_cny"] == 0.16
    with pytest.raises(SystemExit):
        run("--resume", "paid")
    assert run("--resume", "paid", "--live", code=3)["new_cost_cny"] == 0
    r = run("--resume", "paid", "--live", "--cache", "--total-budget", ".3")
    assert len(calls) == 3 and r["pending"] == 0
    assert r["new_cost_cny"] == 0.08 and r["spent_cny"] == 0.24
    assert r["summary"]["auto"]["total_cny"] == 0.24
    data = run(*opts, "--run-id", "copied")
    assert data["cached"] == 3 and data["spent_cny"] == data["new_cost_cny"] == 0
    assert data["summary"]["auto"]["total_cny"] == 0.24
    assert run(*opts, "--dry-run")["cached"] == 3
    assert run(*opts, "--repeat", "2", "--dry-run")["pending"] == 6
    assert run(*opts, "--timeout", "7", "--dry-run")["cached"] == 0
    assert run("--regrade", "paid")["new_cost_cny"] == 0
    assert len(calls) == 3


def test_resume_after_crash_holds_unconfirmed_cost(tmp_path):
    ledger = batch.Ledger(tmp_path, {}, 0.3)
    assert ledger.reserve("a", 0.1) and ledger.reserve("b", 0.1)
    ledger.stage("a", dict(cost_cny=0.03, error="TimeoutError"), "")
    ledger.finish("a", ledger.pending["a"])
    resumed = batch.Ledger(tmp_path, {}, None, state=batch.load(tmp_path / "state.json"))
    assert resumed.committed == pytest.approx(0.2)
    assert resumed.state["uncertain"] == pytest.approx(0.17)
    assert resumed.reserve("b", 0.1)
    assert not resumed.reserve("c", 0.1)
    with pytest.raises(ValueError):
        resumed.reserve("a", 0.1)
    with pytest.raises(ValueError):
        batch.Ledger(tmp_path, {"changed": 1}, None, state=batch.load(tmp_path / "state.json"))
    with batch.locked(tmp_path), pytest.raises(ValueError):
        with batch.locked(tmp_path):
            pytest.fail("duplicate writer")


def test_bad_grade_recovered_without_inference(tmp_path, run, monkeypatch):
    original = compare.judge

    def fail(*_):
        raise RuntimeError("container unavailable")

    monkeypatch.setattr(compare, "judge", fail)
    with pytest.raises(SystemExit):
        run("--run-id", "recover", "--cases", "single", "--variants", "auto")
    state = batch.load(tmp_path / "runs/recover/state.json")
    assert not state["rows"] and len(state["pending_grade"]) == 1
    monkeypatch.setattr(compare, "_run_one", lambda _: pytest.fail("regenerated candidate"))
    monkeypatch.setattr(compare, "judge", original)
    assert run("--resume", "recover")["summary"]["auto"]["passed"] == 1
    assert run("--resume", "recover")["new_cost_cny"] == 0


def test_regrade_is_independent_and_rejects_tamper(tmp_path, run, monkeypatch):
    r = run("--run-id", "abc", "--variants", "auto", "--cases", "rename")
    assert r["summary"]["auto"]["passed"] == 1
    assert r["summary"]["auto"]["first_round_completion_rate"] == 1
    assert r["summary"]["auto"]["review_repairs"] == 0
    assert r["trials"][0]["followups"] == []
    assert r["summary"]["auto"]["followup_reasons"] == {}
    assert r["summary"]["auto"]["no_progress_stops"] == 0
    assert r["trials"][0]["rounds"] == [
        {"write_attempts": 2, "unresolved_tool_errors": 0, "net_files": 2, "edit_gap": ""}
    ]
    folder = tmp_path / "runs/abc"
    patch = folder / "rename-auto-1.patch"
    assert "--- a/app.py" in patch.read_text()
    original = (folder / "report.json").read_bytes()
    monkeypatch.setattr(compare, "_run_one", lambda _: pytest.fail("inference"))
    monkeypatch.setattr(compare, "judge", lambda r, *_: dict(r, passed=False, false_complete=True))
    result = run("--regrade", "abc", code=1)
    assert result["regraded"] and result["summary"]["auto"]["false_complete"] == 1
    assert (folder / "report.json").read_bytes() == original
    patch.write_text("changed")
    with pytest.raises(SystemExit):
        run("--regrade", "abc")


def test_real_regrade_always_uses_container(run, monkeypatch):
    run("--suite", "real", "--run-id", "real", "--variants", "auto", "--cases", "dag")
    calls = []
    baseline = regressions.CASES["dag"][1]["task.py"][0]

    def verify(key, files, *, docker):
        assert key == "dag" and docker
        calls.append(key)
        return files["task.py"].rstrip("\n") != baseline

    monkeypatch.setattr(regressions, "verify", verify)
    proc = compare.subprocess.run

    def inspect(cmd, *args, **kwargs):
        if cmd[0] == "docker":
            return compare.subprocess.CompletedProcess(cmd, 0, "docker-image")
        return proc(cmd, *args, **kwargs)

    monkeypatch.setattr(compare.subprocess, "run", inspect)
    monkeypatch.setattr(compare, "DeepSeekClient", lambda *_: pytest.fail("no client"))
    r = run("--regrade", "real")
    assert r["verifier"] == "docker" and r["new_cost_cny"] == 0
    assert len(calls) == 3


@pytest.mark.parametrize("result", ["", "a", "a\n", "b\r\n", "中文\n", "extra\n+diff\n"])
def test_patch_roundtrip(tmp_path, result):
    files = {"x.py": ("a", "b")}
    (tmp_path / "x.py").write_bytes(result.encode())
    patch = patches.capture(tmp_path, files)
    assert patches.restore(files, patch) == {"x.py": result}
    (tmp_path / "other").touch()
    assert patches.capture(tmp_path, files) is None
    assert not patches.grade("smoke", files, None, real=False, docker=False)


@pytest.mark.parametrize(
    "opts",
    [
        ["--run-id", "../outside"],
        ["--resume", "missing"],
        ["--cases", "dag"],
        ["--variants", "flash", "flash"],
        ["--budget", "nan"],
        ["--total-budget", "0"],
        ["--total-budget", "-1"],
        ["--repeat", "0"],
        ["--timeout", "0"],
    ],
)
def test_invalid_batch_options(run, opts):
    with pytest.raises(SystemExit) as error:
        run(*opts)
    assert error.value.code == 2


def test_report_from_raw_ignores_saved_summary(capsys):
    path = Path(__file__).parents[1] / "benchmarks/results/0.2.1-budget.json"
    assert execute(["stats", "--report", str(path), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"]["runs"] == 36 and report["total"]["completed"] == 19
    assert report["summary"]["auto"]["cny_per_completed"] == pytest.approx(0.0694, abs=0.00001)


def test_parallel_grading_failure_keeps_sibling_candidates(tmp_path, run, monkeypatch):
    def fake(job):
        case, variant, repeat, _ = job
        return dict(
            case=case,
            variant=variant,
            repeat=repeat,
            seconds=1,
            cost_cny=0.05,
            reported=False,
            error=None,
        ), ""

    monkeypatch.setattr(compare, "_run_one", fake)

    def fail(*_):
        raise RuntimeError("container unavailable")

    monkeypatch.setattr(compare, "judge", fail)
    with pytest.raises(SystemExit):
        run("--live", "--run-id", "workers", "--variants", "auto", "--jobs", "3")
    state = batch.load(tmp_path / "runs/workers/state.json")
    assert len(state["pending_grade"]) == 3
    assert not state["reserved"]


def test_preflight_only_checks_missing_cases(tmp_path, run, monkeypatch):
    common = ["--suite", "real", "--variants", "auto", "--cache", "--cases"]
    run(*common, "dag")
    checks = []
    monkeypatch.setattr(compare, "preflight", lambda cases, docker: checks.append(list(cases)))
    data = run("--run-id", "partial", *common, "dag", "retry")
    assert data["cached"] == 1 and checks == [["retry"]]
    checks.clear()
    data = run(*common, "dag", "retry")
    assert data["cached"] == 2 and not checks
    folder = tmp_path / "runs/partial"
    state = batch.load(folder / "state.json")
    state["pending_grade"]["retry-auto-1"] = state["rows"].pop("retry-auto-1")
    batch.save(folder / "state.json", state)
    monkeypatch.setattr(compare, "_run_one", lambda _: pytest.fail("regenerated candidate"))
    data = run("--resume", "partial")
    assert data["pending"] == 0 and checks == [["retry"]]


def test_insufficient_budget_skips_preflight_and_inference(run, monkeypatch):
    def unexpected(*args):
        pytest.fail("cannot afford any new trials")

    monkeypatch.setattr(compare, "preflight", unexpected)
    monkeypatch.setattr(compare, "_run_one", unexpected)
    monkeypatch.setattr(
        compare.subprocess,
        "run",
        lambda *a, **k: compare.subprocess.CompletedProcess(a, 0, "image"),
    )
    data = run(
        "--live",
        "--suite",
        "real",
        "--variants",
        "auto",
        "--cases",
        "dag",
        "--budget",
        "0.10",
        "--total-budget",
        "0.01",
        code=3,
    )
    assert data["pending"] == 1 and data["new_cost_cny"] == 0
