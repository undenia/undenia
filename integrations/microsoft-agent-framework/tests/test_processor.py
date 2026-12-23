# SPDX-License-Identifier: Apache-2.0
"""AgentIdentityProcessor on hand-made spans shaped like Agent Framework's."""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from undenia_agent_framework import AgentIdentityProcessor
from undenia_agent_framework._processor import AGENT_ID, AGENT_NAME

IDENTITY = {AGENT_ID: "invoice-agent-1", AGENT_NAME: "invoice_agent"}


def setup(
    capacity: int = 10_000,
) -> tuple[trace.Tracer, AgentIdentityProcessor, InMemorySpanExporter]:
    processor = AgentIdentityProcessor(capacity)
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(processor)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider.get_tracer("agent_framework"), processor, exporter


def attrs(exporter: InMemorySpanExporter) -> dict[str, dict[str, object]]:
    return {s.name: dict(s.attributes or {}) for s in exporter.get_finished_spans()}


def test_copies_the_identity_set_after_the_agent_span_started() -> None:
    """Agent Framework starts the span, then sets its attributes; children start later."""
    tracer, processor, exporter = setup()
    agent = tracer.start_span("invoke_agent invoice_agent")
    agent.set_attributes({"gen_ai.operation.name": "invoke_agent", **IDENTITY})
    with trace.use_span(agent, end_on_exit=True):
        with tracer.start_as_current_span("chat gpt-e2e") as chat:
            chat.set_attribute("gen_ai.operation.name", "chat")
            with tracer.start_as_current_span("POST /v1/responses"):
                pass
        with tracer.start_as_current_span("execute_tool lookup_invoice"):
            pass
    got = attrs(exporter)
    for name in ("chat gpt-e2e", "POST /v1/responses", "execute_tool lookup_invoice"):
        assert {k: got[name][k] for k in IDENTITY} == IDENTITY, name
    assert got["chat gpt-e2e"]["gen_ai.operation.name"] == "chat"
    assert processor.open_spans == 0
    assert processor.errors == 0


def test_a_nested_agent_names_itself() -> None:
    tracer, _, exporter = setup()
    outer = tracer.start_span("invoke_agent outer")
    outer.set_attributes({AGENT_ID: "outer-1", AGENT_NAME: "outer"})
    with trace.use_span(outer, end_on_exit=True):
        with tracer.start_as_current_span("execute_tool ask_inner"):
            inner = tracer.start_span("invoke_agent inner")
            # Not copied onto the agent span, even before its own attributes are set.
            assert AGENT_ID not in (inner.attributes or {})  # type: ignore[attr-defined]
            inner.set_attributes({AGENT_ID: "inner-1"})
            with trace.use_span(inner, end_on_exit=True):
                with tracer.start_as_current_span("chat inner-model"):
                    pass
    got = attrs(exporter)
    assert got["execute_tool ask_inner"][AGENT_ID] == "outer-1"
    assert got["invoke_agent inner"] == {AGENT_ID: "inner-1"}
    # The inner agent has no name: only its id is copied, never the outer name.
    assert got["chat inner-model"] == {AGENT_ID: "inner-1"}


def test_existing_identity_and_root_spans_are_left_alone() -> None:
    tracer, _, exporter = setup()
    agent = tracer.start_span("invoke_agent a")
    agent.set_attributes(IDENTITY)
    with trace.use_span(agent, end_on_exit=True):
        with tracer.start_as_current_span("chat x", attributes={AGENT_NAME: "own"}):
            pass
    with tracer.start_as_current_span("chat orphan"):
        pass
    got = attrs(exporter)
    assert got["chat x"] == {AGENT_NAME: "own"}
    assert got["chat orphan"] == {}


def test_an_agent_without_identity_gives_nothing() -> None:
    tracer, _, exporter = setup()
    with tracer.start_as_current_span("workflow run"), tracer.start_as_current_span("chat y"):
        pass
    assert attrs(exporter)["chat y"] == {}


def test_long_labels_are_cut() -> None:
    tracer, _, exporter = setup()
    agent = tracer.start_span("invoke_agent long")
    agent.set_attributes({AGENT_NAME: "é" * 300})
    with trace.use_span(agent, end_on_exit=True), tracer.start_as_current_span("chat z"):
        pass
    name = attrs(exporter)["chat z"][AGENT_NAME]
    assert isinstance(name, str)
    assert len(name.encode()) <= 256
    assert set(name) == {"é"}


def test_capacity_bounds_memory() -> None:
    tracer, processor, _ = setup(capacity=3)
    spans = [tracer.start_span(f"s{i}") for i in range(10)]
    assert processor.open_spans == 3
    for s in spans:
        s.end()
    assert processor.open_spans == 0
    processor.shutdown()
    assert processor.force_flush() is True


def test_failures_are_counted_not_raised() -> None:
    processor = AgentIdentityProcessor()
    processor.on_start(object())  # type: ignore[arg-type]
    processor.on_end(object())  # type: ignore[arg-type]
    assert processor.errors == 2
