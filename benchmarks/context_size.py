"""Offline input-size probe for the fixed Auto replay. Run via python -m benchmarks.context_size."""

from __future__ import annotations

import asyncio
import json
from argparse import Namespace
from collections import Counter
from unittest.mock import patch

from benchmarks import compare


async def measure() -> dict:
    counts: Counter = Counter()
    sizes: Counter = Counter()
    replay = compare.replay

    def instrument(files, case):
        respond = replay(files, case)

        async def record(messages, model_role, **kwargs):
            tools = kwargs.get("tools")
            phase = "worker" if tools else "planner"
            if not tools and "Runtime evidence:" in messages[-1]["content"]:
                phase = "review"
            data = {"messages": messages}
            if tools:
                data["tools"] = tools
            if kwargs.get("json_output"):
                data["response_format"] = {"type": "json_object"}
            counts[phase] += 1
            sizes[phase] += len(
                json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            )
            return await respond(messages, model_role, **kwargs)

        return record

    args = Namespace(suite="real", live=False, budget=1, timeout=30)
    with patch.object(compare, "replay", instrument):
        for case in compare.regressions.CASES:
            row, _ = await compare.trial(case, "auto", args)
            if not row["reported"] or row["error"]:
                raise RuntimeError(f"Replay failed for {case}")
    return {"requests": counts, "input_bytes": sizes, "total_bytes": sum(sizes.values())}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure()), indent=2))
