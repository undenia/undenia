# SPDX-License-Identifier: Apache-2.0
"""A failing, slow or unreachable gateway never breaks or holds the agent."""

from __future__ import annotations

import asyncio
import time

import app
import harness
import pytest

from conftest import Collector
from undenia_agent_framework import AgentIdentityProcessor, instrument

RUNS = 4


@pytest.fixture(autouse=True)
def _provider_env(provider_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", provider_url)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")


def timed_runs() -> float:
    async def go() -> None:
        for _ in range(RUNS):
            assert await app.run_case("tool")
            assert await app.run_case("tool-error")

    started = time.monotonic()
    asyncio.run(go())
    return time.monotonic() - started


@pytest.fixture
def baseline() -> float:
    """The same runs without any tracer provider (Agent Framework spans are no-ops)."""
    timed_runs()  # warm up
    return timed_runs()


def test_unreachable_gateway(baseline: float) -> None:
    dead = f"http://127.0.0.1:{harness.free_port()}"
    inst = instrument(dead, "tok", timeout=1)
    elapsed = timed_runs()
    assert elapsed < baseline * 3 + 1.0, (elapsed, baseline)
    inst.force_flush(5000)
    stats = inst.stats()
    assert stats.exported_spans == 0
    assert stats.failed_spans > 0


@pytest.mark.parametrize("status", [401, 500, 503])
def test_refusing_gateway(collector: Collector, status: int) -> None:
    collector.status = status
    inst = instrument(collector.url, "bad-token", timeout=1)
    timed_runs()
    inst.force_flush(5000)
    assert collector.requests
    assert inst.stats().failed_spans > 0
    assert inst.stats().exported_spans == 0


def test_slow_gateway_does_not_hold_the_agent(baseline: float, collector: Collector) -> None:
    collector.delay = 3.0
    instrument(collector.url, "tok", timeout=1)
    elapsed = timed_runs()
    assert elapsed < baseline * 3 + 1.0, (elapsed, baseline)


def test_full_queue_drops_spans_without_blocking(baseline: float, collector: Collector) -> None:
    collector.delay = 1.0
    instrument(collector.url, "tok", timeout=1, max_queue_size=1)
    elapsed = timed_runs()
    assert elapsed < baseline * 3 + 1.0, (elapsed, baseline)


def test_a_broken_processor_never_breaks_the_agent(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: AgentIdentityProcessor, span: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(AgentIdentityProcessor, "_on_start", boom)
    inst = instrument(collector.url, "tok", timeout=1)
    timed_runs()
    assert inst.force_flush(5000)
    stats = inst.stats()
    assert stats.errors > 0
    assert stats.exported_spans > 0
