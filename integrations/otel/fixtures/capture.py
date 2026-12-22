# SPDX-License-Identifier: Apache-2.0
"""Capture the OTLP requests an instrumented app sends, as test fixtures.

Runs an app with its OTLP/HTTP trace exporter pointed at a local capture
server and its OpenAI client pointed at the fake provider of ``e2e/``, then
writes each request body (decompressed protobuf) to the output directory,
named after the spans it holds. No network, no real key: the prompts and
answers are the placeholder marks of ``e2e/app.py`` and ``fake_provider.py``.

Usage (from integrations/otel)::

    uv run --no-sync python fixtures/capture.py \\
        --out ../../gateway/tests/fixtures/otlp/python-openai-v2-latest \\
        --env OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental \\
        --env OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=span_only \\
        -- python e2e/app.py

Other apps (``fixtures/apps/*.py``) are run with their framework installed
on the fly, for example ``uv run --no-sync --with pydantic-ai-slim[openai]==X
python fixtures/capture.py --out ... -- python fixtures/apps/pydantic_ai_app.py``.
"""

from __future__ import annotations

import argparse
import gzip
import os
import re
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "e2e"))

import fake_provider
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

BODIES: list[bytes] = []


class Capture(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        if self.headers.get("transfer-encoding", "").lower() == "chunked":
            raw = b""
            while size := int(self.rfile.readline().strip() or b"0", 16):
                raw += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
        else:
            raw = self.rfile.read(int(self.headers.get("content-length", "0")))
        if self.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        if "json" in (self.headers.get("content-type") or ""):
            raw = b"JSON" + raw
        BODIES.append(raw)
        self.send_response(200)
        self.send_header("content-type", "application/x-protobuf")
        self.send_header("content-length", "0")
        self.end_headers()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def name_of(body: bytes, index: int) -> str:
    if body.startswith(b"JSON"):
        return f"{index:02d}.json"
    req = ExportTraceServiceRequest.FromString(body)
    names = [s.name for rs in req.resource_spans for ss in rs.scope_spans for s in ss.spans]
    label = re.sub(r"[^a-z0-9]+", "-", "_".join(names).lower()).strip("-")[:60] or "empty"
    return f"{index:02d}-{label}.pb"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--env", action="append", default=[], help="NAME=VALUE for the app")
    parser.add_argument("cmd", nargs="+")
    args = parser.parse_args()

    otlp_port, provider_port = free_port(), free_port()
    server = ThreadingHTTPServer(("127.0.0.1", otlp_port), Capture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake_provider.start(provider_port)
    env = {
        **os.environ,
        "E2E_SIMPLE": "1",
        "E2E_SERVICE": "fixture-app",
        "OPENAI_BASE_URL": f"http://127.0.0.1:{provider_port}/v1",
        "OPENAI_API_KEY": "fixture-key",
        "FAKE_PROVIDER_PORT": str(provider_port),
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{otlp_port}/v1/traces",
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{otlp_port}",
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_METRICS_EXPORTER": "none",
    }
    for item in args.env:
        key, _, value = item.partition("=")
        env[key] = value
    cmd = [sys.executable if args.cmd[0] == "python" else args.cmd[0], *args.cmd[1:]]
    subprocess.run(cmd, env=env, check=True, timeout=300)
    server.shutdown()
    args.out.mkdir(parents=True, exist_ok=True)
    for old in args.out.glob("*"):
        old.unlink()
    for i, body in enumerate(BODIES):
        path = args.out / name_of(body, i)
        path.write_bytes(body[4:] if body.startswith(b"JSON") else body)
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
