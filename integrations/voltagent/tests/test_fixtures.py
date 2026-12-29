# SPDX-License-Identifier: Apache-2.0
"""Mapping checks on the captured spans, and on a live run (no gateway needed).

Each capture runs the cases of ``typescript/app.ts``. These tests check every
attribute the receiver's Vercel AI SDK table reads
(``gateway/src/otlp/tables.rs``), so a new release that changes them shows up
here.
"""

from __future__ import annotations

from collections import Counter

import pytest

import fake_provider
import spans
from conftest import Collector, run_app
from spans import SpanData

# (agent, tool) of every tool call, and model calls per agent.
TOOLS = Counter(
    {
        ("invoice_agent", "lookup_invoice"): 2,
        ("invoice_agent", "charge_card"): 1,
        ("desk_agent", "delegate_task"): 1,
        ("clerk_agent", "lookup_invoice"): 1,
    }
)
MODEL_CALLS = Counter({"invoice_agent": 8, "desk_agent": 2, "clerk_agent": 2})


def check(got: list[SpanData]) -> None:
    # Only the AI SDK's spans leave: VoltAgent's own stay in its observability.
    assert {s.scope for s in got} == {"ai"}
    calls = [s for s in got if s.is_model_call]
    assert Counter(s.agent for s in calls) == MODEL_CALLS
    assert sum(s.error for s in calls) == 1
    for s in calls:
        assert s.content("request") is not None
        assert s.attrs["ai.model.provider"] == "openai.chat"
        if s.error:
            assert s.attrs["ai.model.id"] == "always-fails"
            assert s.content("response") is None
            assert [name for name, _ in s.events] == ["exception"]
            continue
        assert s.attrs["ai.response.model"] == "gpt-e2e"
        assert s.attrs["ai.response.id"]
        # Structured answers still use the older names of the token counts.
        names = ("promptTokens", "completionTokens")
        if "Object" not in s.operation:
            names = ("inputTokens", "outputTokens")
        assert all(int(s.attrs[f"ai.usage.{name}"]) > 0 for name in names)
        assert s.content("response") is not None
    tools = [s for s in got if s.is_tool_call]
    assert Counter((s.agent, str(s.attrs["ai.toolCall.name"])) for s in tools) == TOOLS
    # VoltAgent hides the failure from the AI SDK; RecordedAgent puts it back.
    assert [s.attrs["ai.toolCall.name"] for s in tools if s.error] == ["charge_card"]
    for s in tools:
        assert s.attrs["ai.toolCall.id"]
        assert s.content("args") is not None
        assert s.content("result") is not None


def test_both_ends_are_captured() -> None:
    assert spans.CAPTURES == ["2.0.0", "2.11.1"]


@pytest.mark.parametrize("capture", spans.CAPTURES)
def test_captured_spans_carry_what_the_receiver_maps(capture: str) -> None:
    check(spans.load(capture))


def test_a_live_run_carries_the_same(provider: fake_provider.Server, collector: Collector) -> None:
    code, _, _, log = run_app(provider, collector.url, "live")
    assert code == 0, log
    assert len(provider.calls) == sum(MODEL_CALLS.values())
    check(spans.parse(body for _, _, body in collector.requests))


def test_the_example_runs(provider: fake_provider.Server, collector: Collector) -> None:
    code, _, _, log = run_app(provider, collector.url, "live", "examples/invoice-agent.ts")
    assert code == 0, log
    assert fake_provider.ANSWER_TEXT in log
    got = spans.parse(body for _, _, body in collector.requests)
    assert sum(s.is_model_call for s in got) == 2
    assert [s.attrs["ai.toolCall.name"] for s in got if s.is_tool_call] == ["lookup_invoice"]
