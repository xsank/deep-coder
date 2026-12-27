"""Release gate for one complete live Python batch and its isolated regrade."""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

from benchmarks import batch, regressions
from deep_coder import __version__

VARIANTS = ("auto", "flash", "parallel")
BASELINE = "7c19de3482fb51579e5bac99b502487d5fd844207c1bf7c0f80bffab67002e4d"
RESULTS = Path(__file__).resolve().parents[1] / "benchmarks" / "results"


def check(report: dict, regrade: dict, implementation: str) -> None:
    """Recompute delivery from individual trials. Never trust aggregate metrics."""
    expected = {(name, variant) for name in regressions.CASES for variant in VARIANTS}
    if len(expected) != 36 or not report.get("run_id") or report["run_id"] != regrade["run_id"]:
        raise ValueError("必须使用同一批次的 12 道原题和三种策略")
    original = {}
    failed = set()
    for data, second in ((report, False), (regrade, True)):
        config = dict(data["config"])
        if second and (config.pop("regrader") != implementation or config != report["config"]):
            raise ValueError("复评的配置或代码与初评不一致")
        if not (
            data["mode"] == "live"
            and data["suite"] == config["suite"] == "real"
            and data["verifier"] == config["verifier"] == "docker"
            and data["regraded"] is second
            and data["budget_per_trial"] == config["budget"] == 0.08
            and (second or data["jobs"] == 6)
            and data["new_cost_cny"] == (0 if second else data["spent_cny"])
            and not any(data[k] for k in ("pending", "cached", "uncertain_cny"))
            and config["live"] is True
            and config["repeat"] == 1
            and config["image"]
            and config["baseline"] == BASELINE
            and config["implementation"] == implementation
            and sorted(config["cases"]) == sorted(regressions.CASES)
            and sorted(config["variants"]) == sorted(VARIANTS)
        ):
            raise ValueError("需要当前代码的完整无缓存实测、原预算及相同 Docker 判分环境")
        rows = {(row["case"], row["variant"]): row for row in data["trials"]}
        if rows.keys() != expected or len(data["trials"]) != len(expected):
            raise ValueError("试验缺失、重复或包含其他题目")
        if not math.isclose(
            sum(row["cost_cny"] for row in rows.values()), data["spent_cny"], abs_tol=1e-8
        ):
            raise ValueError("逐题费用与批次不符")
        for key, row in rows.items():
            evidence = dict(row)
            for field in ("passed", "false_complete", "grading_seconds"):
                evidence.pop(field)
            if second and original[key] != evidence:
                raise ValueError(f"{key} 的补丁或执行记录已改变")
            original[key] = evidence
            if not (
                row["repeat"] == 1
                and row["passed"] is True
                and row["reported"] is True
                and row["agent_status"] == "complete"
                and row["false_complete"] is False
                and not row.get("cached")
                and not row["error"]
                and not row["failure_code"]
                and re.fullmatch("[a-f0-9]{64}", row["patch_sha256"] or "")
                and row["requests"] > 0
                and math.isfinite(row["cost_cny"])
                and row["cost_cny"] > 0
                and row["estimated_requests"] == row["unpriced_requests"] == 0
            ):
                failed.add("/".join(key))
    if failed:
        raise ValueError("未完整交付或缺少证据 " + ", ".join(sorted(failed)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=RESULTS / f"{__version__}-real.json")
    parser.add_argument(
        "--regrade", type=Path, default=RESULTS / f"{__version__}-real-regrade.json"
    )
    args = parser.parse_args()
    try:
        check(
            json.loads(args.report.read_text(encoding="utf-8")),
            json.loads(args.regrade.read_text(encoding="utf-8")),
            batch.implementation(),
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"发布检查未通过。{exc}") from exc
    print("Auto、Flash、Parallel 均完整交付 12/12，隔离复评通过 36/36。")


if __name__ == "__main__":
    main()
