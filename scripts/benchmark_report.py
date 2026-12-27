"""Refresh or check the README table from committed per-trial data, without inference."""

import argparse
import json
from pathlib import Path

from deep_coder.reporting import summarize, table

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "benchmarks/results/0.2.1-budget.json"
BEGIN = "<!-- benchmark:begin -->"
END = "<!-- benchmark:end -->"


def render():
    data = json.loads(SOURCE.read_text(encoding="utf-8"))
    if (data["mode"], data["suite"], data["verifier"]) != ("live", "real", "docker"):
        raise ValueError("首页仅展示真实容器评测")
    rows = data["trials"]
    if len(rows) != 36 or len({(r["case"], r["variant"]) for r in rows}) != 36:
        raise ValueError("历史付费样本数量不匹配")
    if any(r.get("cached") or r["cost_cny"] is None for r in rows):
        raise ValueError("首页不能混入复用缓存或缺失计费的记录")
    return table(summarize(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    path = ROOT / "README.md"
    doc = path.read_text(encoding="utf-8")
    before, old = doc.split(BEGIN)
    _, after = old.split(END)
    updated = before + BEGIN + "\n\n" + render() + "\n\n" + END + after
    if args.write:
        path.write_text(updated, encoding="utf-8")
    elif updated != doc:
        raise SystemExit("评测表与逐题记录不符，请运行 python scripts/benchmark_report.py --write")


if __name__ == "__main__":
    main()
