# SPDX-License-Identifier: Apache-2.0
"""The app and the example, run in-process against the fake provider (no network, no key)."""

from __future__ import annotations

import asyncio
import runpy
from collections.abc import Sequence
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from strands import Agent
from strands.models.openai import OpenAIModel

import app
import fake_provider
from conftest import ROOT, Collector, Switch


def by_op(spans: Sequence[ReadableSpan], op: str) -> list[ReadableSpan]:
    return [s for s in spans if (s.attributes or {}).get("gen_ai.operation.name") == op]


def test_app_cases(switch: Switch, provider_env: fake_provider.Server) -> None:
    asyncio.run(app.run_cases())
    spans = switch.memory.get_finished_spans()
    chats, tools = by_op(spans, "chat"), by_op(spans, "execute_tool")
    assert len(chats) == 7
    assert [s.attributes["gen_ai.tool.name"] for s in tools if s.attributes] == [
        "lookup_invoice",
        "lookup_invoice",
        "charge_card",
    ]
    for s in chats + tools:
        assert s.attributes is not None
        assert s.attributes["gen_ai.agent.id"] == "invoice-agent-1"
        assert s.attributes["gen_ai.agent.name"] == app.AGENT_NAME
    # Case 1 sends a plain request where the release can (`stream=False`), the others stream.
    plain = "stream" in getattr(OpenAIModel.OpenAIConfig, "__annotations__", {})
    assert [c.get("stream") for c in provider_env.calls[:3]] == [not plain, not plain, True]


def test_app_without_agent_id(
    switch: Switch, provider_env: fake_provider.Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_AGENT_ID", "")
    asyncio.run(app.run_cases())
    chats = by_op(switch.memory.get_finished_spans(), "chat")
    assert chats
    assert all("gen_ai.agent.id" not in (s.attributes or {}) for s in chats)


def test_app_refuses_a_failing_model_that_answers(
    switch: Switch, provider_env: fake_provider.Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = app.model
    monkeypatch.setattr(app, "model", lambda model_id="gpt-e2e", stream=True: real())
    with pytest.raises(SystemExit, match="answered"):
        asyncio.run(app.run_cases())


@pytest.mark.parametrize("setup", ["documented", "simple"])
def test_app_setup(setup: str, monkeypatch: pytest.MonkeyPatch, collector: Collector) -> None:
    monkeypatch.setenv("APP_SETUP", setup)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", f"{collector.url}/v1/otlp/traces")
    telemetry = app.setup()
    telemetry.tracer_provider.get_tracer("t").start_span("probe").end()
    telemetry.tracer_provider.shutdown()
    assert [s.name for s in collector.spans()] == ["probe"]


def test_app_main(
    switch: Switch,
    provider_env: fake_provider.Server,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    collector: Collector,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", f"{collector.url}/v1/otlp/traces")
    assert app.main() == 0
    assert '"elapsed"' in capsys.readouterr().out
    assert by_op(switch.memory.get_finished_spans(), "execute_tool")


def test_example(
    switch: Switch,
    provider_env: fake_provider.Server,
    monkeypatch: pytest.MonkeyPatch,
    collector: Collector,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("UNDENIA_GATEWAY_URL", collector.url)
    monkeypatch.setenv("UNDENIA_TOKEN", "example-token")
    monkeypatch.setenv("MODEL_ID", "gpt-e2e")
    ns: dict[str, Any] = runpy.run_path(str(ROOT / "examples" / "invoice_agent.py"))
    # Strands' spans go to the global provider (the test's); the example's own
    # exporter is checked with a span of its provider.
    ns["telemetry"].tracer_provider.get_tracer("t").start_span("example-probe").end()
    ns["main"]()
    assert fake_provider.ANSWER_TEXT in capsys.readouterr().out
    path, raw_headers, _ = collector.requests[0]
    headers = {k.lower(): v for k, v in raw_headers.items()}
    assert path == "/v1/otlp/traces"
    assert headers["authorization"] == "Bearer example-token"
    assert headers["content-encoding"] == "gzip"
    assert [s.name for s in collector.spans()] == ["example-probe"]
    spans = switch.memory.get_finished_spans()
    for s in by_op(spans, "chat") + by_op(spans, "execute_tool"):
        assert s.attributes is not None
        assert s.attributes["gen_ai.agent.id"] == "invoice-agent-1"


class Exploding(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise RuntimeError("exporter broke")

    def shutdown(self) -> None:
        return


def test_a_broken_exporter_never_breaks_the_agent(
    switch: Switch, provider_env: fake_provider.Server
) -> None:
    switch.target = Exploding()
    asyncio.run(app.run_cases())
    assert len(provider_env.calls) == 7


def test_trace_attributes_can_name_the_model_provider(
    switch: Switch, provider_env: fake_provider.Server
) -> None:
    """The guide's optional fix for the provider gap: ``trace_attributes`` win."""
    agent = Agent(
        model=app.model(),
        name=app.AGENT_NAME,
        tools=[app.lookup_invoice],
        callback_handler=None,
        trace_attributes={"gen_ai.agent.id": "invoice-agent-1", "gen_ai.provider.name": "openai"},
    )
    agent(app.PROMPT_TEXT)
    chats = by_op(switch.memory.get_finished_spans(), "chat")
    assert chats
    for s in chats:
        assert s.attributes is not None
        assert s.attributes["gen_ai.provider.name"] == "openai"
