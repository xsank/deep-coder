"""Cost reports must distinguish failed work from unreported test successes."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from benchmarks import regressions
from benchmarks.compare import summarize


def test_local_verifier_refuses_generated_code():
    with pytest.raises(ValueError, match="容器"):
        regressions.verify("dag", {"task.py": "raise RuntimeError()"}, docker=False)


def test_isolation_and_no_docker_fallback():
    with patch(
        "benchmarks.regressions.subprocess.run", return_value=SimpleNamespace(returncode=125)
    ) as run:
        with pytest.raises(RuntimeError, match="Docker"):
            regressions.verify("dag", {"task.py": "def value(): pass"}, docker=True)
        assert run.call_count == 1
        command = run.call_args.args[0]
        assert command[:2] == ["docker", "run"]
        for flag in (
            "--network=none",
            "--cap-drop=ALL",
            "--read-only",
            "--pull=never",
            "--user=65534:65534",
            "--security-opt=no-new-privileges",
        ):
            assert flag in command
        assert "--volume" not in command and "--mount" not in command


def test_failed_costs_and_budget_are_visible_even_when_tests_pass():
    rows = [
        dict(
            variant="auto",
            seconds=1,
            cost_cny=0.03,
            passed=True,
            reported=True,
            false_complete=False,
            requests=4,
            error=None,
        ),
        dict(
            variant="auto",
            seconds=3,
            cost_cny=0.09,
            passed=True,
            reported=False,
            false_complete=False,
            requests=7,
            error="budget",
        ),
    ]
    report = summarize(rows)["auto"]
    assert report["budget_stops"] == 1 and report["timeouts"] == 0
    assert report["completion_rate"] == 0.5 and report["pass_rate"] == 1
    assert report["passed_unreported"] == 1 and report["errors"] == 1
    assert report["cny_per_completed"] == pytest.approx(0.12)
