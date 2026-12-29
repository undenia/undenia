# SPDX-License-Identifier: Apache-2.0
"""What Langflow's Phoenix tracer really sends, checked on the captured fixtures.

Every attribute the receiver's OpenInference table reads
(``gateway/src/otlp/tables.rs``) is checked on the spans of each case: model
calls (plain, streamed, failed), tool calls (MCP and built-in, failed),
Langflow's component spans and the run span.
"""

from __future__ import annotations

import json

import pytest

import scrub_check
from spans import CAPTURES, FIXTURES, SpanData, load, resource, versions

SERVICE = "fixture-app"


def llm_calls(capture: str) -> list[SpanData]:
    return [s for s in load(capture) if s.kind == "LLM" and not s.component]


def tools(capture: str) -> list[SpanData]:
    return [s for s in load(capture) if s.kind == "TOOL"]


def components(capture: str, kind: str) -> list[SpanData]:
    return [s for s in load(capture) if s.component and s.kind == kind]


def test_captures_exist() -> None:
    assert CAPTURES, "no capture in tests/fixtures"
    for capture in CAPTURES:
        assert versions(capture)["langflow"] == capture.removeprefix("langflow-")


@pytest.mark.parametrize("capture", CAPTURES)
def test_resource_names_the_service_only(capture: str) -> None:
    res = resource(capture)
    assert res["service.name"] == SERVICE
    assert set(res) <= {
        "service.name",
        "telemetry.sdk.language",
        "telemetry.sdk.name",
        "telemetry.sdk.version",
    }


@pytest.mark.parametrize("capture", CAPTURES)
def test_one_scope_for_every_span(capture: str) -> None:
    for path in sorted((FIXTURES / capture).glob("*.pb")):
        assert scrub_check.scopes(path) == {"langflow.services.tracing.arize_phoenix"}


@pytest.mark.parametrize("capture", CAPTURES)
def test_model_calls(capture: str) -> None:
    calls = llm_calls(capture)
    # model, streamed, failed, then two per agent run (tool call, answer) x 3.
    assert len(calls) == 9
    for s in calls:
        assert s.attrs["llm.provider"] == "openai"
        assert s.attrs["llm.system"] == "openai"
        assert s.attrs["llm.model_name"] in ("gpt-4o-mini", "always-fails")
        assert s.content("request") is not None
        assert "llm.input_messages.0.message.content" in s.attrs
        assert "llm.invocation_parameters" in s.attrs
        if s.error:
            assert s.attrs["llm.model_name"] == "always-fails"
            # An empty generation, still hashed as the response.
            assert "llm.output_messages.0.message.content" not in s.attrs
            assert "llm.token_count.prompt" not in s.attrs
        else:
            assert s.content("response") is not None
            assert s.attrs["llm.token_count.prompt"] > 0
            assert s.attrs["llm.token_count.completion"] > 0
            assert s.attrs["llm.finish_reason"] in ("stop", "tool_calls")
    assert [s.error for s in calls].count(True) == 1


@pytest.mark.parametrize("capture", CAPTURES)
def test_streamed_model_call_is_complete(capture: str) -> None:
    (s,) = [
        s
        for s in llm_calls(capture)
        if s.attrs["llm.input_messages.0.message.content"] == "MARK summarise the payroll of bob"
    ]
    assert '"stream": true' in str(s.attrs["llm.invocation_parameters"])
    assert s.attrs["llm.output_messages.0.message.content"] == "MARK alice owes 42 on invoice 77"
    assert s.attrs["llm.token_count.completion"] > 0


@pytest.mark.parametrize("capture", CAPTURES)
def test_failed_model_call(capture: str) -> None:
    (s,) = [s for s in llm_calls(capture) if s.error]
    assert s.exception_type is not None
    assert "model refused" in s.status_message  # the provider's error text: hashed, never copied


@pytest.mark.parametrize("capture", CAPTURES)
def test_tool_calls(capture: str) -> None:
    spans = tools(capture)
    names = [s.attrs["tool.name"] for s in spans]
    assert names[:2] == ["lookup_invoice", "evaluate_expression"]
    assert set(names[2:]) == {"void_invoice"}  # the agent retries the failing tool
    for s in spans:
        assert s.content("args") is not None
        assert "tool_call.id" not in s.attrs  # the receiver falls back to the span id
        if s.error:
            assert s.attrs["tool.name"] == "void_invoice"
            assert s.content("result") is None
            assert s.exception_type == "ValueError"
        else:
            result = json.loads(s.attrs["output.value"])
            assert result["type"] == "tool"


@pytest.mark.parametrize("capture", CAPTURES)
def test_component_spans(capture: str) -> None:
    """Langflow's own span per component run: OpenInference kind in lower case."""
    spans = [s for s in load(capture) if s.component]
    kinds = {s.attrs["openinference.span.kind"] for s in spans}
    assert kinds == {"chain", "llm", "agent"}
    # Gap 1 of design 0026: the receiver upper-cases the kind, so each Language
    # Model component run also reads as a model call, with no model name.
    model_components = components(capture, "LLM")
    assert len(model_components) == 3
    for s in model_components:
        assert "llm.model_name" not in s.attrs
        assert s.content("request") is not None
        assert '"api_key": "*****"' in str(s.attrs["input.value"])  # masked by Langflow
    assert len(components(capture, "AGENT")) == 3


@pytest.mark.parametrize("capture", CAPTURES)
def test_run_span_names_the_flow_but_no_agent(capture: str) -> None:
    roots = [s for s in load(capture) if s.name == "Langflow"]
    flows = [s.attrs["langflow.flow_name"] for s in roots]
    assert flows[:3] == ["invoice-prompt", "invoice-prompt-stream", "invoice-prompt-fails"]
    assert set(flows[3:]) == {"invoice-agent"}
    for s in load(capture):
        # Nothing the receiver reads as an agent name (gap 2 of design 0026).
        assert "agent.name" not in s.attrs
        assert "graph.node.id" not in s.attrs


@pytest.mark.parametrize("capture", CAPTURES)
def test_fixtures_hold_no_content(capture: str) -> None:
    assert scrub_check.problems(FIXTURES / capture) == []
