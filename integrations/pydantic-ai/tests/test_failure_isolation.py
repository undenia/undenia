# SPDX-License-Identifier: Apache-2.0
"""A failing, slow or unreachable gateway never breaks or holds the agent."""

from __future__ import annotations

import time
from collections.abc import Iterator

import harness
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from conftest import Collector
from undenia_pydantic_ai import AgentNameProcessor, Instrumentation, instrument

RUNS = 5


def agent(url: str) -> Agent[None, str]:
    client = AsyncOpenAI(base_url=url, api_key="unused", max_retries=0)
    a = Agent(OpenAIChatModel("gpt-e2e", provider=OpenAIProvider(openai_client=client)), name="a")

    @a.tool_plain
    def lookup_invoice(customer: str, note: str) -> str:
        return "ok"

    return a


def timed_runs(url: str) -> float:
    a = agent(url)
    started = time.monotonic()
    for _ in range(RUNS):
        assert a.run_sync("hello").output
    return time.monotonic() - started


@pytest.fixture
def baseline(provider_url: str) -> float:
    Agent.instrument_all(False)
    timed_runs(provider_url)  # warm up
    return timed_runs(provider_url)


@pytest.fixture
def cleanup() -> Iterator[list[Instrumentation]]:
    made: list[Instrumentation] = []
    yield made
    for inst in made:
        inst.shutdown()
    Agent.instrument_all(False)


def test_unreachable_gateway(
    provider_url: str, baseline: float, cleanup: list[Instrumentation]
) -> None:
    dead = f"http://127.0.0.1:{harness.free_port()}"
    inst = instrument(dead, "tok", timeout=1)
    cleanup.append(inst)
    elapsed = timed_runs(provider_url)
    assert elapsed < baseline * 3 + 1.0, (elapsed, baseline)
    inst.force_flush(5000)
    stats = inst.stats()
    assert stats.exported_spans == 0
    assert stats.failed_spans > 0


@pytest.mark.parametrize("status", [401, 500, 503])
def test_refusing_gateway(
    provider_url: str, collector: Collector, cleanup: list[Instrumentation], status: int
) -> None:
    collector.status = status
    inst = instrument(collector.url, "bad-token", timeout=1)
    cleanup.append(inst)
    timed_runs(provider_url)
    inst.force_flush(5000)
    assert collector.requests
    assert inst.stats().failed_spans > 0
    assert inst.stats().exported_spans == 0


def test_slow_gateway_does_not_hold_the_agent(
    provider_url: str, baseline: float, collector: Collector, cleanup: list[Instrumentation]
) -> None:
    collector.delay = 3.0
    inst = instrument(collector.url, "tok", timeout=1)
    cleanup.append(inst)
    elapsed = timed_runs(provider_url)
    assert elapsed < baseline * 3 + 1.0, (elapsed, baseline)


def test_full_queue_drops_spans_without_blocking(
    provider_url: str, baseline: float, collector: Collector, cleanup: list[Instrumentation]
) -> None:
    collector.delay = 1.0
    inst = instrument(collector.url, "tok", timeout=1, max_queue_size=1)
    cleanup.append(inst)
    elapsed = timed_runs(provider_url)
    assert elapsed < baseline * 3 + 1.0, (elapsed, baseline)


def test_a_broken_processor_never_breaks_the_agent(
    provider_url: str,
    collector: Collector,
    cleanup: list[Instrumentation],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(self: AgentNameProcessor, span: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(AgentNameProcessor, "_on_start", boom)
    inst = instrument(collector.url, "tok", timeout=1)
    cleanup.append(inst)
    timed_runs(provider_url)
    assert inst.force_flush(5000)
    stats = inst.stats()
    assert stats.errors > 0
    assert stats.exported_spans > 0
