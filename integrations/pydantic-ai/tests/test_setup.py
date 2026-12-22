# SPDX-License-Identifier: Apache-2.0
"""instrument() and traces_url(): configuration, refusals, what the exporter gets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from pydantic_ai import Agent

import undenia_pydantic_ai
from undenia_pydantic_ai import _setup, instrument, traces_url


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    for var in (
        "UNDENIA_ENDPOINT",
        "UNDENIA_TOKEN",
        "UNDENIA_CA_FILE",
        "UNDENIA_CLIENT_CERT",
        "UNDENIA_CLIENT_KEY",
        "OTEL_SERVICE_NAME",
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    Agent.instrument_all(False)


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
    assert inst.stats() == undenia_pydantic_ai.Stats(0, 0, 0, 0)
    inst.shutdown()


def test_arguments_and_default_service(captured: dict[str, Any]) -> None:
    inst = instrument(
        "https://gw.example.com",
        "tok",
        service_version="2.0",
        timeout=2.0,
        instrumentation_version=3,
    )
    assert "certificate_file" not in captured
    assert "client_certificate_file" not in captured
    assert captured["timeout"] == 2.0
    attrs = inst.tracer_provider.resource.attributes
    assert attrs["service.name"] == "pydantic-ai"
    assert attrs["service.version"] == "2.0"
    settings = Agent._instrument_default
    assert not isinstance(settings, bool)
    assert settings.include_content is True
    assert settings.include_binary_content is False
    assert settings.version == 3
    assert inst.force_flush(1000) is True
    inst.shutdown()
    inst.shutdown()


def test_existing_provider_is_reused_not_shut_down(captured: dict[str, Any]) -> None:
    provider = TracerProvider()
    inst = instrument(
        "https://gw.example.com", "tok", tracer_provider=provider, instrument_all_agents=False
    )
    assert inst.tracer_provider is provider
    assert Agent._instrument_default is False
    inst.shutdown()
    # Still usable by its owner.
    with provider.get_tracer("t").start_as_current_span("s") as span:
        assert span.is_recording()
    provider.shutdown()


class Exploding(TracerProvider):
    def force_flush(self, timeout_millis: int = 30000) -> bool:
        raise RuntimeError("flush")

    def shutdown(self) -> None:
        raise RuntimeError("shutdown")


def test_flush_and_shutdown_never_raise(tmp_path: Path) -> None:
    for owns in (True, False):
        inst = instrument(
            "https://gw.example.com",
            "tok",
            tracer_provider=Exploding(shutdown_on_exit=False),
            instrument_all_agents=False,
        )
        inst._owns_provider = owns
        assert inst.force_flush() is False
        inst.shutdown()
