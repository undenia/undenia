# SPDX-License-Identifier: Apache-2.0
"""Time spent in the processor's span hooks, on the agent's thread.

Replays the recorded spans of a run (tests/fixtures/spans.json) through the
processor, with a transport that discards the events, and reports the cost
of ``on_span_end`` per call span. ``uv run python bench/overhead.py``
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.spans import FakeTrace, scenario
from undenia.client import Client

from openai_agents_undenia import UndeniaTracingProcessor


class Discard:
    def send(self, batch: list[bytes]) -> None:
        return


def main(rounds: int = 300) -> None:
    proc = UndeniaTracingProcessor(
        client_factory=lambda a, n: Client(agent_id=a, agent_name=n, transport=Discard())
    )
    workflow, spans = scenario("responses_tool")
    calls = [s for s in spans if s.span_data.type in {"response", "function"}]
    timings: list[float] = []
    for i in range(rounds):
        trace = FakeTrace(f"trace_{i}", workflow)
        proc.on_trace_start(trace)  # type: ignore[arg-type]
        for span in sorted(spans, key=lambda s: s.started_at or ""):
            proc.on_span_start(span)  # type: ignore[arg-type]
        for span in spans:
            started = time.perf_counter()
            proc.on_span_end(span)  # type: ignore[arg-type]
            if span in calls:
                timings.append((time.perf_counter() - started) * 1000)
        proc.on_trace_end(trace)  # type: ignore[arg-type]
    proc.close()
    timings.sort()
    p99 = timings[int(len(timings) * 0.99) - 1]
    print(f"{len(timings)} call spans: p50 {statistics.median(timings):.3f} ms, p99 {p99:.3f} ms")


if __name__ == "__main__":
    main()
