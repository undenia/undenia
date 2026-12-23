# SPDX-License-Identifier: Apache-2.0
"""Capture the OTLP requests of ``e2e/app.py`` as content-free test fixtures.

Reuses the receiver's capture harness (``gateway/tests/otlp/capture/``): its
scrubber (canaries become ``MARK``, the fake key, local paths and the host
name become placeholders, resource attributes are reduced to ``service.*`` /
``telemetry.*``, and every request is re-checked) and its attribute summary
(``attributes.json``, what the weekly canary diffs).

Runs ``e2e/app.py`` with ``APP_SETUP=capture`` (one OTLP request per case)
against a local capture server and the fake provider of ``e2e/``, then writes
``NN-<case>.pb``, ``attributes.json`` and ``versions.json`` to ``--out``.
No network beyond the package index, no real provider, no real key.

Usage (from integrations/microsoft-agent-framework), for the installed
release::

    uv run --no-sync python fixtures/capture.py --out tests/fixtures/1.29.0

and for another release, in a throw-away environment::

    uv run --no-sync --with agent-framework-core==1.0.0 --with agent-framework-openai==1.0.0 \\
        python fixtures/capture.py --out tests/fixtures/1.0.0

``--env NAME=VALUE`` passes a variable to the app (for example
``OTEL_SEMCONV_STABILITY_OPT_IN=http`` for the baseline conventions).
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
HARNESS = ROOT.parents[1] / "gateway" / "tests" / "otlp" / "capture"
# The harness has a fake_provider module too: ours (with failures) must win.
sys.path.insert(0, str(HARNESS))
sys.path.insert(0, str(ROOT / "e2e"))

import attributes  # type: ignore[import-not-found]  # noqa: E402
import fake_provider  # noqa: E402
import scrub  # type: ignore[import-not-found]  # noqa: E402
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (  # noqa: E402
    ExportTraceServiceRequest,
)

CASES = ("tool", "stream", "model-error", "tool-error", "chat-completions")
VERSIONS_OF = ("agent-framework-core", "agent-framework-openai", "openai", "opentelemetry-sdk")


class _Capture(BaseHTTPRequestHandler):
    traces: list[bytes]
    logs: list[bytes]

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length", "0")))
        if self.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        if self.path.rstrip("/").endswith("/traces"):
            self.traces.append(raw)
        elif self.path.rstrip("/").endswith("/v1/logs"):
            self.logs.append(raw)
        self.send_response(200)
        self.send_header("content-type", "application/x-protobuf")
        self.send_header("content-length", "0")
        self.end_headers()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def scrub_stacks(body: bytes) -> bytes:
    """Replace stack traces (paths of the throw-away environment) by a placeholder."""
    req = ExportTraceServiceRequest.FromString(body)
    for rs in req.resource_spans:
        for ss in rs.scope_spans:
            for span in ss.spans:
                for event in span.events:
                    for attr in event.attributes:
                        if attr.key == "exception.stacktrace":
                            attr.value.string_value = "STACK-MARK (scrubbed)"
    return bytes(req.SerializeToString())


def _version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "not installed"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--env", action="append", default=[], help="NAME=VALUE for the app")
    parser.add_argument(
        "cmd", nargs="*", help="the app to run instead of e2e/app.py (the .NET app, for example)"
    )
    args = parser.parse_args()

    otlp_port, provider_port = _free_port(), _free_port()
    handler: type[_Capture] = type("Capture", (_Capture,), {"traces": [], "logs": []})
    server = ThreadingHTTPServer(("127.0.0.1", otlp_port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    provider = fake_provider.start(provider_port)
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "OPENAI_"))},
        "APP_SETUP": "capture",
        "APP_SERVICE": "fixture-app",
        "APP_CASES": ",".join(CASES),
        "OPENAI_BASE_URL": f"http://127.0.0.1:{provider_port}/v1",
        "OPENAI_API_KEY": scrub.API_KEY,
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{otlp_port}/v1/traces",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "APP_FLUSH_EACH": "1",
        # The .NET app builds its exporter from these (as the guide shows).
        "UNDENIA_ENDPOINT": f"http://127.0.0.1:{otlp_port}",
        "UNDENIA_TOKEN": "capture-token",
        "PYTHONUNBUFFERED": "1",
    }
    for item in args.env:
        key, _, value = item.partition("=")
        env[key] = value
    try:
        cmd = args.cmd or [sys.executable, str(ROOT / "e2e" / "app.py")]
        subprocess.run(cmd, env=env, check=True, timeout=300)
    finally:
        server.shutdown()
        provider.shutdown()
    if len(handler.traces) != len(CASES):
        raise SystemExit(f"expected {len(CASES)} OTLP requests, got {len(handler.traces)}")
    bodies = [scrub_stacks(scrub.scrub(b)) for b in handler.traces]
    for i, body in enumerate(bodies):
        if left := scrub.problems(body):
            raise SystemExit(f"request {i} still holds {left}")
        for needle in (b"site-packages", b"Traceback", b"/tmp/"):
            if needle in body:
                raise SystemExit(f"request {i} still holds {needle!r}")
    args.out.mkdir(parents=True, exist_ok=True)
    for old in args.out.glob("*"):
        old.unlink()
    for i, (case, body) in enumerate(zip(CASES, bodies, strict=True)):
        path = args.out / f"{i:02d}-{case}.pb"
        path.write_bytes(body)
        print(path)
    (args.out / "attributes.json").write_text(attributes.dump(attributes.summarize(bodies)))
    versions = {n: _version(n) for n in VERSIONS_OF}
    if args.cmd:
        # Another runtime: name it in --env APP_VERSIONS='{"Microsoft.Agents.AI": "..."}'.
        versions = json.loads(env.get("APP_VERSIONS", "{}"))
    (args.out / "versions.json").write_text(json.dumps(versions, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
