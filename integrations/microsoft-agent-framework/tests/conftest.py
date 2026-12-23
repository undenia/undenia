# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import gzip
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.util._once import Once

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "e2e"))
sys.path.insert(0, str(HERE))

import fake_provider  # noqa: E402
import harness  # noqa: E402

AF_VERSION = tuple(int(x) for x in version("agent-framework-core").split(".")[:3])
_SETTINGS = ("enable_instrumentation", "enable_sensitive_data", "otel_semconv_stability_opt_in")


def reset_global_tracer_provider() -> None:
    """Forget the global tracer provider (OpenTelemetry sets it once per process)."""
    trace._TRACER_PROVIDER_SET_ONCE = Once()
    trace._TRACER_PROVIDER = None


@pytest.fixture(autouse=True)
def _isolated_globals() -> Iterator[None]:
    """Each test starts without a global tracer provider and with Agent Framework's defaults."""
    from agent_framework.observability import OBSERVABILITY_SETTINGS

    saved = {
        k: getattr(OBSERVABILITY_SETTINGS, k)
        for k in _SETTINGS
        if hasattr(OBSERVABILITY_SETTINGS, k)
    }
    reset_global_tracer_provider()
    yield
    current = trace.get_tracer_provider()
    shutdown = getattr(current, "shutdown", None)
    if shutdown is not None:
        shutdown()
    reset_global_tracer_provider()
    for k, v in saved.items():
        setattr(OBSERVABILITY_SETTINGS, k, v)


@pytest.fixture(scope="session")
def provider_url() -> Iterator[str]:
    port = harness.free_port()
    server = fake_provider.start(port)
    yield f"http://127.0.0.1:{port}/v1"
    server.shutdown()


@pytest.fixture
def memory() -> tuple[TracerProvider, InMemorySpanExporter]:
    """A global tracer provider exporting to memory (shut down after the test)."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return provider, exporter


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

    def spans(self) -> list[Any]:
        out = []
        for _, _, body in self.requests:
            req = ExportTraceServiceRequest.FromString(body)
            for rs in req.resource_spans:
                for ss in rs.scope_spans:
                    out.extend(ss.spans)
        return out


@pytest.fixture
def collector() -> Iterator[Collector]:
    c = Collector()
    yield c
    c.server.shutdown()
