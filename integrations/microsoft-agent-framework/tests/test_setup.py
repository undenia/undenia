# SPDX-License-Identifier: Apache-2.0
"""instrument(), enable_agent_framework() and traces_url(): configuration and refusals."""

from __future__ import annotations

from typing import Any

import pytest
from agent_framework.observability import OBSERVABILITY_SETTINGS
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider

import undenia_agent_framework
from undenia_agent_framework import _setup, enable_agent_framework, instrument, traces_url

HAS_OPT_IN = hasattr(OBSERVABILITY_SETTINGS, "otel_semconv_stability_opt_in")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "UNDENIA_ENDPOINT",
        "UNDENIA_TOKEN",
        "UNDENIA_CA_FILE",
        "UNDENIA_CLIENT_CERT",
        "UNDENIA_CLIENT_KEY",
        "OTEL_SERVICE_NAME",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The arguments the OTLP exporter is built with."""
    seen: dict[str, Any] = {}
    real = OTLPSpanExporter

    def fake(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(endpoint=kwargs["endpoint"], timeout=kwargs["timeout"])

    monkeypatch.setattr(_setup, "OTLPSpanExporter", fake)
    return seen


@pytest.mark.parametrize(
    ("given", "url"),
    [
        ("https://gw.example.com", "https://gw.example.com/v1/otlp/traces"),
        ("https://gw.example.com:8443/", "https://gw.example.com:8443/v1/otlp/traces"),
        ("https://gw.example.com/v1/otlp/traces", "https://gw.example.com/v1/otlp/traces"),
        ("https://gw.example.com/undenia", "https://gw.example.com/undenia/v1/otlp/traces"),
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080/v1/otlp/traces"),
        ("http://localhost:8080", "http://localhost:8080/v1/otlp/traces"),
        ("http://[::1]:8080", "http://[::1]:8080/v1/otlp/traces"),
    ],
)
def test_traces_url(given: str, url: str) -> None:
    assert traces_url(given) == url


@pytest.mark.parametrize(
    "bad",
    [
        "gw.example.com",
        "ftp://gw.example.com",
        "https://user:secret@gw.example.com",
        "https://gw.example.com/?token=abc",
        "https://gw.example.com/#frag",
        "http://gw.example.com",
        "http://10.0.0.8:8080",
    ],
)
def test_traces_url_refusals(bad: str) -> None:
    with pytest.raises(ValueError, match=r"endpoint|plain http"):
        traces_url(bad)


def test_plain_http_on_a_private_network_when_allowed() -> None:
    url = traces_url("http://undenia-gateway:8080", allow_insecure_http=True)
    assert url == "http://undenia-gateway:8080/v1/otlp/traces"


def test_refused_configurations() -> None:
    with pytest.raises(ValueError, match="no Undenia endpoint"):
        instrument(token="t")
    with pytest.raises(ValueError, match="no gateway token"):
        instrument("https://gw.example.com")
    with pytest.raises(ValueError, match="single line"):
        instrument("https://gw.example.com", "t\r\nx-evil: 1")
    with pytest.raises(ValueError, match="positive"):
        instrument("https://gw.example.com", "t", timeout=0)
    # Nothing was set up.
    assert not isinstance(trace.get_tracer_provider(), TracerProvider)


def test_from_environment(monkeypatch: pytest.MonkeyPatch, captured: dict[str, Any]) -> None:
    monkeypatch.setenv("UNDENIA_ENDPOINT", "https://gw.example.com")
    monkeypatch.setenv("UNDENIA_TOKEN", "tok-from-env")
    monkeypatch.setenv("UNDENIA_CA_FILE", "/etc/undenia/ca.pem")
    monkeypatch.setenv("UNDENIA_CLIENT_CERT", "/etc/undenia/client.pem")
    monkeypatch.setenv("UNDENIA_CLIENT_KEY", "/etc/undenia/client.key")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "billing")
    inst = instrument()
    assert captured["endpoint"] == "https://gw.example.com/v1/otlp/traces"
    assert captured["headers"] == {"authorization": "Bearer tok-from-env"}
    assert captured["certificate_file"] == "/etc/undenia/ca.pem"
    assert captured["client_certificate_file"] == "/etc/undenia/client.pem"
    assert captured["client_key_file"] == "/etc/undenia/client.key"
    assert captured["compression"].value == "gzip"
    assert inst.endpoint == captured["endpoint"]
    attrs = inst.tracer_provider.resource.attributes
    assert attrs["service.name"] == "billing"
    assert "service.version" not in attrs
    assert inst.stats() == undenia_agent_framework.Stats(0, 0, 0, 0)
    inst.shutdown()


def test_creates_and_sets_the_global_provider(captured: dict[str, Any]) -> None:
    inst = instrument("https://gw.example.com", "tok", service_version="2.0", timeout=2.0)
    assert "certificate_file" not in captured
    assert "client_certificate_file" not in captured
    assert captured["timeout"] == 2.0
    assert inst.owns_provider
    assert trace.get_tracer_provider() is inst.tracer_provider
    attrs = inst.tracer_provider.resource.attributes
    assert attrs["service.name"] == "agent-framework"
    assert attrs["service.version"] == "2.0"
    assert OBSERVABILITY_SETTINGS.ENABLED
    assert OBSERVABILITY_SETTINGS.SENSITIVE_DATA_ENABLED
    assert inst.force_flush(1000) is True
    inst.shutdown()
    inst.shutdown()


def test_joins_an_existing_global_provider(captured: dict[str, Any]) -> None:
    """configure_otel_providers(), Azure Monitor or a hand-made setup keep their provider."""
    existing = TracerProvider(shutdown_on_exit=False)
    trace.set_tracer_provider(existing)
    inst = instrument("https://gw.example.com", "tok", service_name="ignored")
    assert inst.tracer_provider is existing
    assert not inst.owns_provider
    inst.shutdown()
    # Still usable by its owner.
    with existing.get_tracer("t").start_as_current_span("s") as span:
        assert span.is_recording()


def test_explicit_provider(captured: dict[str, Any]) -> None:
    provider = TracerProvider(shutdown_on_exit=False)
    inst = instrument("https://gw.example.com", "tok", tracer_provider=provider)
    assert inst.tracer_provider is provider
    assert not inst.owns_provider
    # Not made global: the caller decides.
    assert trace.get_tracer_provider() is not provider
    inst.shutdown()
    provider.shutdown()


def test_sensitive_data_can_be_left_off(captured: dict[str, Any]) -> None:
    inst = instrument("https://gw.example.com", "tok", sensitive_data=False)
    assert OBSERVABILITY_SETTINGS.ENABLED
    assert not OBSERVABILITY_SETTINGS.SENSITIVE_DATA_ENABLED
    inst.shutdown()


@pytest.mark.skipif(not HAS_OPT_IN, reason="Agent Framework < 1.15 has no semconv opt-in")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (None, None),
        ("gen_ai_latest_experimental", "gen_ai_latest_experimental"),
        ("http", "http,gen_ai_latest_experimental"),
        ("http, database ", "http,database,gen_ai_latest_experimental"),
        ("", "gen_ai_latest_experimental"),
    ],
)
def test_latest_conventions_are_kept(before: str | None, after: str | None) -> None:
    OBSERVABILITY_SETTINGS.otel_semconv_stability_opt_in = before
    enable_agent_framework()
    assert OBSERVABILITY_SETTINGS.otel_semconv_stability_opt_in == after
    assert OBSERVABILITY_SETTINGS.use_latest_experimental_gen_ai_semconv
    assert OBSERVABILITY_SETTINGS.emit_tool_call_attributes


@pytest.mark.skipif(not HAS_OPT_IN, reason="Agent Framework < 1.15 has no semconv opt-in")
def test_baseline_can_be_kept_on_purpose() -> None:
    OBSERVABILITY_SETTINGS.otel_semconv_stability_opt_in = "http"
    enable_agent_framework(latest_conventions=False)
    assert OBSERVABILITY_SETTINGS.otel_semconv_stability_opt_in == "http"
    assert not OBSERVABILITY_SETTINGS.use_latest_experimental_gen_ai_semconv


class Exploding(TracerProvider):
    def force_flush(self, timeout_millis: int = 30000) -> bool:
        raise RuntimeError("flush")

    def shutdown(self) -> None:
        raise RuntimeError("shutdown")


def test_flush_and_shutdown_never_raise() -> None:
    for owns in (True, False):
        inst = instrument(
            "https://gw.example.com", "tok", tracer_provider=Exploding(shutdown_on_exit=False)
        )
        inst.owns_provider = owns
        assert inst.force_flush() is False
        inst.shutdown()
