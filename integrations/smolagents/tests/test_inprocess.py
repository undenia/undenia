# SPDX-License-Identifier: Apache-2.0
"""The app and the example against the fake provider, spans in memory."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

import app
import fake_provider
import invoice_agent
import spans
from conftest import SERVICE, Switch
from test_fixtures import TOOLS


def test_the_cases(provider_env: fake_provider.Server, switch: Switch) -> None:
    assert app.run_cases() == [fake_provider.ANSWER_TEXT] * 3
    assert len(provider_env.calls) == 7
    got = spans.from_sdk(switch.memory.get_finished_spans())
    calls = [s for s in got if s.is_model_call]
    tools = [s for s in got if s.is_tool_call]
    assert len(calls) == 7
    assert sum(s.error for s in calls) == 1
    assert sorted(str(s.attrs["tool.name"]) for s in tools) == TOOLS
    assert [s.attrs["tool.name"] for s in tools if s.error] == ["charge_card"]
    # The content is on the spans; the receiver hashes it at reception.
    assert any(app.PROMPT in str(s.content("request")) for s in calls)
    assert any(app.TOOL_RESULT in str(s.content("result")) for s in tools)
    resource = switch.memory.get_finished_spans()[0].resource.attributes
    assert resource["service.name"] == SERVICE


class Provider:
    def __init__(self) -> None:
        self.closed = False

    def shutdown(self) -> None:
        self.closed = True


@pytest.mark.parametrize("module", [invoice_agent, app])
def test_main_runs_with_the_documented_setup(
    provider_env: fake_provider.Server,
    switch: Switch,
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
) -> None:
    provider = Provider()
    # smolagents is already instrumented for the session.
    monkeypatch.setattr(invoice_agent, "setup_tracing", lambda: provider)
    assert module.main() in (None, 0)
    assert provider.closed
    got = spans.from_sdk(switch.memory.get_finished_spans())
    assert "lookup_invoice" in {s.attrs.get("tool.name") for s in got}


def test_setup_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Instrumentor:
        def instrument(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    monkeypatch.setattr(invoice_agent, "SmolagentsInstrumentor", Instrumentor)
    monkeypatch.setenv("OTEL_SERVICE_NAME", "billing")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://127.0.0.1:9/v1/otlp/traces")
    provider = invoice_agent.setup_tracing()
    assert seen["tracer_provider"] is provider
    assert provider.resource.attributes["service.name"] == "billing"
    provider.shutdown()


def test_a_failed_model_call_that_does_not_fail_is_reported(
    provider_env: fake_provider.Server, switch: Switch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app, "FAIL_MODEL", "gpt-e2e")
    with pytest.raises(RuntimeError, match="did not fail"):
        app.run_cases()


class Broken(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise RuntimeError("exporter down")

    def shutdown(self) -> None:
        return


def test_a_broken_exporter_never_breaks_the_agent(
    provider_env: fake_provider.Server, switch: Switch
) -> None:
    switch.target = Broken()
    assert app.run_cases() == [fake_provider.ANSWER_TEXT] * 3
