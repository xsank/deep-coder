"""Release eligibility is based on one original paid matrix, never on its printed percentage."""

from copy import deepcopy

import pytest

from benchmarks import batch, regressions
from scripts.check_delivery import BASELINE, VARIANTS, check


@pytest.fixture
def reports():
    source = regressions.CASES
    assert (
        batch.fingerprint({k: [p, {n: v[0] for n, v in f.items()}] for k, (p, f) in source.items()})
        == BASELINE
    )
    config = dict(
        suite="real",
        cases=list(source),
        variants=list(VARIANTS),
        repeat=1,
        budget=0.08,
        verifier="docker",
        live=True,
        image="test",
        baseline=BASELINE,
        implementation="dev",
    )
    trials = [
        dict(
            variant=variant,
            case=case,
            repeat=1,
            passed=True,
            reported=True,
            agent_status="complete",
            false_complete=False,
            error=None,
            failure_code=None,
            patch_sha256=batch.fingerprint([variant, case]),
            requests=4,
            cost_cny=0.01,
            estimated_requests=0,
            unpriced_requests=0,
            grading_seconds=0.1,
        )
        for variant in VARIANTS
        for case in source
    ]
    original = dict(
        run_id="example",
        config=config,
        trials=trials,
        pending=0,
        cached=0,
        uncertain_cny=0,
        regraded=False,
        budget_per_trial=0.08,
        jobs=6,
        suite="real",
        mode="live",
        verifier="docker",
        spent_cny=0.36,
        new_cost_cny=0.36,
    )
    second = deepcopy(original)
    second.update(regraded=True, jobs=1, new_cost_cny=0)
    second["config"]["regrader"] = "dev"
    return original, second


def test_complete_live_and_regrade(reports):
    first, second = reports
    second["trials"][0]["grading_seconds"] = 0.22
    check(first, second, "dev")
    with pytest.raises(ValueError):
        check(first, second, "different")


@pytest.mark.parametrize(
    "mutation",
    [
        lambda r: r.update(run_id="other"),
        lambda r: r.update(mode="replay"),
        lambda r: r.update(cached=1),
        lambda r: r.update(uncertain_cny=0.01),
        lambda r: r.update(pending=1),
        lambda r: r.update(budget_per_trial=1),
        lambda r: r["config"].update(image="different"),
        lambda r: r["config"].update(baseline="other"),
        lambda r: r["trials"].pop(),
        lambda r: r["trials"].append(r["trials"][0]),
        lambda r: r["trials"][0].update(passed=False),
        lambda r: r["trials"][0].update(reported=False),
        lambda r: r["trials"][0].update(cached=True),
        lambda r: r["trials"][0].update(patch_sha256="0" * 64),
        lambda r: r["trials"][0].update(error="budget"),
        lambda r: r["trials"][0].update(estimated_requests=1),
        lambda r: r["trials"][0].update(cost_cny=0),
    ],
)
@pytest.mark.parametrize("index", [0, 1])
def test_any_gap_is_blocking(reports, mutation, index):
    mutation(reports[index])
    with pytest.raises(ValueError):
        check(*reports, "dev")
