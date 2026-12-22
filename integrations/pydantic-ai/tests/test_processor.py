# SPDX-License-Identifier: Apache-2.0
"""AgentNameProcessor on hand-made spans (the shapes of Pydantic AI 1.0, 1.x and 2.x)."""

from __future__ import annotations

from typing import Any

import pytest
from opentelemetry.sdk.trace import Span, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from undenia_pydantic_ai import AgentNameProcessor
from undenia_pydantic_ai._processor import AGENT_NAME, MAX_NAME_BYTES


def setup(
    capacity: int = 10_000,
) -> tuple[TracerProvider, AgentNameProcessor, InMemorySpanExporter]:
    provider = TracerProvider()
    processor = AgentNameProcessor(capacity)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(processor)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, processor, exporter


def by_name(exporter: InMemorySpanExporter) -> dict[str, Any]:
    return {s.name: dict(s.attributes or {}) for s in exporter.get_finished_spans()}


def test_legacy_run_span_names_itself_and_its_descendants() -> None:
    provider, processor, exporter = setup()
    pyd = provider.get_tracer("pydantic-ai", "1.0.0")
    with pyd.start_as_current_span("agent run", attributes={"agent_name": "invoice_agent"}):
        with pyd.start_as_current_span("chat gpt", attributes={"gen_ai.operation.name": "chat"}):
            pass
        with pyd.start_as_current_span("running tools"):
            with pyd.start_as_current_span("running tool", attributes={"gen_ai.tool.name": "t"}):
                assert processor.open_spans == 3
    spans = by_name(exporter)
    assert all(a[AGENT_NAME] == "invoice_agent" for a in spans.values())
    assert processor.open_spans == 0
    assert processor.errors == 0


def test_own_name_is_kept_and_nested_agents_name_their_own_spans() -> None:
    provider, _, exporter = setup()
    pyd = provider.get_tracer("pydantic-ai", "2.83.0")
    with pyd.start_as_current_span("invoke_agent outer", attributes={AGENT_NAME: "outer"}):
        with pyd.start_as_current_span("execute_tool delegate"):
            with pyd.start_as_current_span("invoke_agent inner", attributes={AGENT_NAME: "inner"}):
                with pyd.start_as_current_span("chat inner-model"):
                    pass
        with pyd.start_as_current_span("chat outer-model", attributes={AGENT_NAME: "set"}):
            pass
    spans = by_name(exporter)
    assert spans["execute_tool delegate"][AGENT_NAME] == "outer"
    assert spans["chat inner-model"][AGENT_NAME] == "inner"
    assert spans["chat outer-model"][AGENT_NAME] == "set"


def test_other_instrumentations_inside_a_run_inherit_but_do_not_name() -> None:
    provider, _, exporter = setup()
    pyd = provider.get_tracer("pydantic-ai", "1.0.0")
    http = provider.get_tracer("opentelemetry.instrumentation.httpx")
    with http.start_as_current_span("outside", attributes={"agent_name": "not-an-agent"}):
        with http.start_as_current_span("child-outside"):
            pass
    with pyd.start_as_current_span("agent run", attributes={"agent_name": "a"}):
        with http.start_as_current_span("POST"):
            pass
    spans = by_name(exporter)
    assert AGENT_NAME not in spans["outside"]
    assert AGENT_NAME not in spans["child-outside"]
    assert spans["POST"][AGENT_NAME] == "a"


def test_spans_without_an_agent_are_untouched() -> None:
    provider, processor, exporter = setup()
    tracer = provider.get_tracer("pydantic-ai", "2.0.0")
    with tracer.start_as_current_span("root"), tracer.start_as_current_span("child"):
        pass
    assert all(AGENT_NAME not in a for a in by_name(exporter).values())
    assert processor.open_spans == 0


def test_long_names_are_cut() -> None:
    provider, _, exporter = setup()
    pyd = provider.get_tracer("pydantic-ai")
    name = "é" * 300
    with pyd.start_as_current_span("agent run", attributes={"agent_name": name}):
        with pyd.start_as_current_span("chat"):
            pass
    got = by_name(exporter)["chat"][AGENT_NAME]
    assert len(got.encode()) <= MAX_NAME_BYTES
    assert name.startswith(got)


def test_capacity_bounds_memory() -> None:
    provider, processor, _ = setup(capacity=2)
    pyd = provider.get_tracer("pydantic-ai")
    spans = [pyd.start_span(f"agent run {i}", attributes={AGENT_NAME: f"a{i}"}) for i in range(5)]
    assert processor.open_spans == 2
    for s in spans:
        s.end()
    assert processor.open_spans == 0


def test_errors_are_counted_never_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, processor, exporter = setup()
    pyd = provider.get_tracer("pydantic-ai")

    def boom(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(Span, "set_attribute", boom)
    with pyd.start_as_current_span("agent run", attributes={"agent_name": "a"}):
        pass
    monkeypatch.undo()
    assert processor.errors == 1
    assert len(exporter.get_finished_spans()) == 1

    class Broken:
        def get_span_context(self) -> None:
            raise RuntimeError("boom")

    processor.on_end(Broken())  # type: ignore[arg-type]
    assert processor.errors == 2


def test_shutdown_and_flush() -> None:
    provider, processor, _ = setup()
    span = provider.get_tracer("pydantic-ai").start_span("agent run", attributes={AGENT_NAME: "a"})
    assert processor.open_spans == 1
    assert processor.force_flush()
    processor.shutdown()
    assert processor.open_spans == 0
    span.end()
