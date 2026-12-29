# SPDX-License-Identifier: Apache-2.0
"""Mapping checks on the captured Agno spans (no gateway needed).

Each capture runs the four cases of ``e2e/app.py``. These tests check every
attribute the receiver's OpenInference table reads
(``gateway/src/otlp/tables.rs``) and pin the gaps design 0034 lists, so a
new release that changes them shows up here.
"""

from __future__ import annotations

import pytest

import spans

TOOLS = ["charge_card", "lookup_invoice", "lookup_invoice"]


def test_both_ends_are_captured() -> None:
    assert spans.CAPTURES == ["2.7.2", "3.3.6"]


@pytest.fixture(params=spans.CAPTURES)
def capture(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def test_model_calls_carry_what_the_receiver_maps(capture: str) -> None:
    calls = [s for s in spans.load(capture) if s.is_model_call]
    assert len(calls) == 7
    assert sum(s.error for s in calls) == 1
    for s in calls:
        assert s.content("request") is not None
        if s.error:
            # Gap: none, the failed call names its model.
            assert s.attrs["llm.model_name"] == "always-fails"
            assert s.content("response") is None
            assert [name for name, _ in s.events] == ["exception"]
            continue
        assert s.attrs["llm.model_name"] == "gpt-e2e"
        assert str(s.attrs["llm.provider"]).lower() == "openai"
        assert s.attrs["llm.token_count.prompt"] > 0
        assert s.attrs["llm.token_count.completion"] > 0
        assert s.content("response") is not None


def test_tool_calls_carry_what_the_receiver_maps(capture: str) -> None:
    tools = [s for s in spans.load(capture) if s.is_tool_call]
    assert sorted(str(s.attrs["tool.name"]) for s in tools) == TOOLS
    assert [s.attrs["tool.name"] for s in tools if s.error] == ["charge_card"]
    for s in tools:
        assert s.content("args") is not None
        # Gap: the model's tool call id is not on the tool span.
        assert "tool_call.id" not in s.attrs
        if not s.error:
            assert s.content("result") is not None


def test_agent_spans(capture: str) -> None:
    agents = [s for s in spans.load(capture) if s.kind == "AGENT"]
    assert len(agents) == 4
    assert {s.attrs["agent.name"] for s in agents} == {"invoice_agent"}
