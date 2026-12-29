# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures.

smolagents is instrumented once for the session, with a span exporter that
forwards, span by span, to whatever exporter a test plugs in
(:class:`Switch`): memory for the in-process tests, the OTLP/HTTP exporter
pointed at a real gateway for the gateway tests.
"""

from __future__ import annotations

import gzip
import os
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for extra in (ROOT / "examples", ROOT / "e2e", HERE):
    sys.path.insert(0, str(extra))

import fake_provider  # noqa: E402
import harness  # noqa: E402

SERVICE = "smolagents-tests"


def _urandom_span_id(self: RandomIdGenerator) -> int:
    return int.from_bytes(os.urandom(8), "big") or 1


def _urandom_trace_id(self: RandomIdGenerator) -> int:
    return int.from_bytes(os.urandom(16), "big") or 1


# The SDK's default ids come from the `random` module, which Hypothesis
# reseeds for every example: every example would get the same ids, and the
# receiver would rightly drop them as exporter retries.
RandomIdGenerator.generate_span_id = _urandom_span_id  # type: ignore[method-assign]
RandomIdGenerator.generate_trace_id = _urandom_trace_id  # type: ignore[method-assign]


class Switch(SpanExporter):
    """Forwards spans to ``target`` (memory by default)."""

    def __init__(self) -> None:
        self.memory = InMemorySpanExporter()
        self.target: SpanExporter = self.memory
        self.tee = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if self.tee and self.target is not self.memory:
            self.memory.export(spans)
        return self.target.export(spans)

    def shutdown(self) -> None:
        return


_SWITCH = Switch()


def _init() -> None:
    from openinference.instrumentation.smolagents import SmolagentsInstrumentor

    resource = Resource.create({"service.name": SERVICE, "service.version": "1.0.0"})
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(SimpleSpanProcessor(_SWITCH))
    SmolagentsInstrumentor().instrument(tracer_provider=tracer_provider)


_init()


@pytest.fixture
def switch() -> Iterator[Switch]:
    _SWITCH.memory.clear()
    _SWITCH.target, _SWITCH.tee = _SWITCH.memory, False
    yield _SWITCH
    _SWITCH.target, _SWITCH.tee = _SWITCH.memory, False
    _SWITCH.memory.clear()


@pytest.fixture(scope="session")
def provider() -> Iterator[fake_provider.Server]:
    server = fake_provider.start(harness.free_port())
    yield server
    server.shutdown()


@pytest.fixture
def provider_env(
    provider: fake_provider.Server, monkeypatch: pytest.MonkeyPatch
) -> fake_provider.Server:
    port = provider.server_address[1]
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{port}/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("MODEL_ID", "gpt-e2e")
    provider.state.update(answer=fake_provider.ANSWER_TEXT, args=fake_provider.TOOL_ARGS)
    provider.calls.clear()
    return provider


@pytest.fixture(scope="session")
def bins() -> Path:
    found = harness.bin_dir()
    if found is None:
        pytest.skip("undenia-gateway / undenia-verify not built (set UNDENIA_BIN_DIR)")
    return found


class Collector:
    """A local OTLP/HTTP endpoint that records requests and answers ``status``."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], bytes]] = []
        self.status = 200
        self.delay = 0.0
        port = harness.free_port()
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("content-length", "0")))
                if self.headers.get("content-encoding") == "gzip":
                    raw = gzip.decompress(raw)
                collector.requests.append((self.path, dict(self.headers.items()), raw))
                time.sleep(collector.delay)
                self.send_response(collector.status)
                self.send_header("content-type", "application/x-protobuf")
                self.send_header("content-length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{port}"


@pytest.fixture
def collector() -> Iterator[Collector]:
    c = Collector()
    yield c
    c.server.shutdown()
