# SPDX-License-Identifier: Apache-2.0
"""The app and the example against the fake provider, spans in memory.

No network beyond loopback, no key. OpenLLMetry is initialized once for the
session by ``conftest.py`` (as the guide documents, with a span-by-span
exporter that the tests point where they need).
"""

from __future__ import annotations

from collections.abc import Sequence

import openai
import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

import app
import fake_provider
import invoice_agent
import spans
from conftest import SERVICE, Switch


def client() -> openai.OpenAI:
    return openai.OpenAI(max_retries=0)


def test_the_cases_give_seven_model_calls_and_three_tool_calls(
    provider_env: fake_provider.Server, switch: Switch
) -> None:
    answers = app.run_cases(client())
    assert answers == [fake_provider.ANSWER_TEXT] * 3
    got = spans.from_sdk(switch.memory.get_finished_spans())
    calls = [s for s in got if s.is_model_call]
    tools = [s for s in got if s.is_tool_call]
    assert len(calls) == 7
    assert len(tools) == 3
    assert [s.attrs.get("gen_ai.is_streaming") for s in calls].count(True) == 2
    assert [s.attrs["gen_ai.request.model"] for s in calls if s.error] == [app.FAIL_MODEL]
    failed_tools = [s for s in tools if s.error]
    assert [s.attrs["gen_ai.tool.name"] for s in failed_tools] == ["charge_card"]
    assert sorted(s.attrs["gen_ai.tool.name"] for s in tools) == [
        "charge_card",
        "lookup_invoice",
        "lookup_invoice",
    ]
    # @agent names every span, the run span included.
    assert {s.attrs.get("gen_ai.agent.name") for s in got} == {"invoice_agent"}
    # Content is on the spans (OpenLLMetry captures it by default); the
    # receiver hashes it at reception.
    assert any(app.PROMPT in str(s.attrs.get("gen_ai.input.messages")) for s in calls)
    assert any(app.TOOL_RESULT in str(s.attrs.get("traceloop.entity.output")) for s in tools)
    resource = switch.memory.get_finished_spans()[0].resource.attributes
    assert resource["service.name"] == SERVICE


def test_the_example_answers_and_traces(provider_env: fake_provider.Server, switch: Switch) -> None:
    out = invoice_agent.answer(client(), "how much does alice owe?")
    assert out == fake_provider.ANSWER_TEXT
    got = spans.from_sdk(switch.memory.get_finished_spans())
    assert sum(1 for s in got if s.is_model_call) == 2
    assert [s.attrs["gen_ai.tool.name"] for s in got if s.is_tool_call] == ["lookup_invoice"]
    assert provider_env.calls[0]["tools"][0]["function"]["name"] == "lookup_invoice"


def test_the_example_without_a_tool_call(
    provider_env: fake_provider.Server, switch: Switch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invoice_agent, "TOOLS", [])
    assert invoice_agent.answer(client(), "hello") == fake_provider.ANSWER_TEXT
    got = spans.from_sdk(switch.memory.get_finished_spans())
    assert sum(1 for s in got if s.is_model_call) == 1


@pytest.mark.parametrize("module", [invoice_agent, app])
def test_main_runs_with_the_documented_setup(
    provider_env: fake_provider.Server,
    switch: Switch,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    module: object,
) -> None:
    calls: list[str] = []
    # Traceloop is already initialized for the session: record the call only.
    monkeypatch.setattr(invoice_agent, "setup_tracing", lambda: calls.append("setup"))
    result = module.main()  # type: ignore[attr-defined]
    assert calls == ["setup"]
    assert result in (None, 0)
    assert fake_provider.ANSWER_TEXT in capsys.readouterr().out or result == 0
    assert switch.memory.get_finished_spans()


def test_setup_tracing_passes_the_documented_options(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_init(**kwargs: object) -> None:
        seen.update(kwargs)

    monkeypatch.setattr("traceloop.sdk.Traceloop.init", fake_init)
    monkeypatch.setenv("OTEL_SERVICE_NAME", "billing")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "https://gw.test/v1/otlp/traces")
    invoice_agent.setup_tracing()
    assert seen["app_name"] == "billing"
    exporter = seen["exporter"]
    assert getattr(exporter, "_endpoint", "") == "https://gw.test/v1/otlp/traces"
    assert "disable_batch" not in seen  # the batch processor (background thread)


def test_flush_without_an_sdk_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("opentelemetry.trace.get_tracer_provider", object)
    invoice_agent.flush()


def test_a_failed_model_call_that_does_not_fail_is_reported(
    provider_env: fake_provider.Server, switch: Switch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app, "FAIL_MODEL", "gpt-e2e")
    with pytest.raises(RuntimeError, match="did not fail"):
        app.run_cases(client())


class Broken(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise RuntimeError("exporter down")

    def shutdown(self) -> None:
        return


def test_a_broken_exporter_never_breaks_the_agent(
    provider_env: fake_provider.Server, switch: Switch
) -> None:
    switch.target = Broken()
    assert app.run_cases(client()) == [fake_provider.ANSWER_TEXT] * 3


def test_content_capture_can_be_turned_off(
    provider_env: fake_provider.Server, switch: Switch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``TRACELOOP_TRACE_CONTENT=false``: no content on the spans, so the gateway
    records the calls with ``body_missing`` (the guide's option for teams that
    must not send content even inside TLS)."""
    monkeypatch.setenv("TRACELOOP_TRACE_CONTENT", "false")
    app.turn(client(), app.PROMPT)
    got = spans.from_sdk(switch.memory.get_finished_spans())
    calls = [s for s in got if s.is_model_call]
    assert calls
    assert all(s.content("request") is None and s.content("response") is None for s in calls)
    raw = str([(s.attrs, s.events) for s in got])
    assert app.PROMPT not in raw
    assert app.TOOL_RESULT not in raw
