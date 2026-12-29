# SPDX-License-Identifier: Apache-2.0
"""The tracer itself, on spans opened by hand."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from haystack.dataclasses import ChatMessage
from haystack.tracing.tracer import NullSpan

from undenia_haystack import UndeniaTracer

from .conftest import MemoryTransport

LLM_OP = "haystack.chat_generator.run"
IN, OUT = "haystack.component.input", "haystack.component.output"
REPLY = {"replies": [ChatMessage.from_assistant("hi", meta={"model": "m"})]}


def test_bad_options() -> None:
    for options in ({"agent_from": ["x"]}, {"default_agent_id": ""}, {"max_clients": 0}):
        with pytest.raises(ValueError, match=r"agent|max_clients"):
            UndeniaTracer(**options)


def test_a_fallback_is_not_counted_twice(make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer()
    with tracer.trace("haystack.agent.step.llm") as outer:
        outer.set_content_tag("haystack.agent.step.llm.input", {"messages": []})
        with pytest.raises(ValueError, match="down"), tracer.trace(LLM_OP):
            raise ValueError("down")
        with tracer.trace(LLM_OP, {"haystack.component.type": "MistralChatGenerator"}) as inner:
            inner.set_content_tag(OUT, REPLY)
        outer.set_content_tag("haystack.agent.step.llm.output", REPLY)
    assert tracer.flush()
    responses = [e["data"] for e in transport.events if e["kind"] == "llm.response"]
    assert [r["status"] for r in responses] == ["error", "ok"]
    assert responses[1]["provider"] == "mistral"


def test_mcp_tool_found_among_the_step_tools(make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer()
    info = SimpleNamespace(url="https://mcp.example.com/x")
    tool = SimpleNamespace(name="search", _server_info=info)
    with tracer.trace("haystack.agent.step") as step:
        with tracer.trace("haystack.agent.step.llm", parent_span=step) as llm:
            llm.set_content_tag("haystack.agent.step.llm.input", {"tools": [[tool]]})
        tags = {"haystack.tool.name": "search"}
        with tracer.trace("haystack.agent.step.tool", tags, parent_span=step) as span:
            span.set_content_tag("haystack.agent.step.tool.input", {"q": "x"})
            span.set_content_tag("haystack.agent.step.tool.output", None)
    assert tracer.flush()
    [result] = [e["data"] for e in transport.events if e["kind"] == "mcp.result"]
    assert result["server"] == "mcp:mcp.example.com"
    assert "result_missing" not in result


def test_request_is_hashed_when_the_call_starts(
    make_tracer: Any, transport: MemoryTransport
) -> None:
    tracer = make_tracer()
    for grow in (False, True):
        messages = [ChatMessage.from_user("a")]
        with tracer.trace(LLM_OP) as span:
            span.set_content_tag(IN, {"messages": messages})
            if grow:
                messages.append(ChatMessage.from_user("b"))
    assert tracer.flush()
    requests = [e["data"] for e in transport.events if e["kind"] == "llm.request"]
    assert requests[0]["body_sha256"] == requests[1]["body_sha256"]


def test_refused_call_is_chained_as_blocked(make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer(strict=True)
    transport.down = True
    with pytest.raises(RuntimeError, match="strict mode"), tracer.trace(LLM_OP) as span:
        span.set_content_tag(IN, {"messages": []})
    transport.down = False
    assert tracer.flush()
    request, response = (e["data"] for e in transport.events)
    assert request["strict_refused"] is response["strict_refused"] is True
    assert response["status"] == "blocked"
    assert request["connector_dropped"] >= 1


def test_connector_errors_never_reach_the_pipeline(make_tracer: Any) -> None:
    seen: list[str] = []

    def on_error(message: str) -> None:
        seen.append(message)
        raise RuntimeError("broken callback")

    tracer = make_tracer(on_error=on_error)

    def broken_factory(_id: str, _name: str) -> Any:
        raise OSError("no client")

    tracer._factory = broken_factory
    with tracer.trace(LLM_OP) as span:
        span.set_content_tag(IN, {"messages": []})
    assert seen == ["undenia-haystack: OSError"]
    assert tracer.stats.errors == 1


def test_clients_are_bounded(make_tracer: Any, transport: MemoryTransport) -> None:
    tracer = make_tracer(max_clients=2)
    for i in range(5):
        tags = {"haystack.pipeline.metadata": {"name": f"p{i}"}}
        with tracer.trace("haystack.pipeline.run", tags), tracer.trace(LLM_OP):
            pass
    assert tracer.stats.clients == 2
    assert tracer.close()
    # The evicted clients send what they hold before they close.
    for _ in range(200):
        if len(transport.events) == 10:
            break
        time.sleep(0.01)
    assert {e["agent"]["id"] for e in transport.events} == {f"p{i}" for i in range(5)}


def test_foreign_parent_and_plain_span(make_tracer: Any) -> None:
    tracer = make_tracer()
    with tracer.trace("mine", parent_span=NullSpan()) as span:
        assert tracer.current_span() is span
        assert span.raw_span() is span
        assert span.get_correlation_data_for_logs() == {}
        span.set_content_tag("mine.content", "x")
    assert tracer.current_span() is None
