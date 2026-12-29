# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: the fake provider, a local OTLP endpoint and the Node app."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TS = ROOT / "typescript"
for extra in (ROOT / "e2e", HERE):
    sys.path.insert(0, str(extra))

import fake_provider  # noqa: E402
import harness  # noqa: E402

SERVICE = "voltagent-tests"


@pytest.fixture
def provider() -> Iterator[fake_provider.Server]:
    server = fake_provider.start(harness.free_port())
    yield server
    server.shutdown()


@pytest.fixture(scope="session")
def bins() -> Path:
    found = harness.bin_dir()
    if found is None:
        pytest.skip("undenia-gateway / undenia-verify not built (set UNDENIA_BIN_DIR)")
    return found


def run_app(
    provider: fake_provider.Server, endpoint: str, token: str, script: str = "app.ts", **extra: str
) -> tuple[int, float, float, str]:
    """Run a TypeScript app; ``(exit code, its own time, total time, output)``."""
    node = shutil.which("node")
    if node is None or not (TS / "node_modules").is_dir():
        pytest.skip("app not installed (pnpm install in typescript/)")
    env = harness.node_env(
        OPENAI_BASE_URL=f"http://127.0.0.1:{provider.server_address[1]}/v1",
        OPENAI_API_KEY="fixture-key",
        OTEL_SERVICE_NAME=SERVICE,
        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=f"{endpoint}/v1/otlp/traces",
        OTEL_EXPORTER_OTLP_TRACES_HEADERS=f"Authorization=Bearer%20{token}",
        **extra,
    )
    started = time.monotonic()
    out = subprocess.run(
        [node, str(TS / script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    total = time.monotonic() - started
    elapsed = float("inf")
    for line in out.stdout.splitlines():
        if line.startswith('{"elapsed"'):
            elapsed = float(json.loads(line)["elapsed"])
    return out.returncode, elapsed, total, out.stdout + out.stderr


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
                raw = harness.otlp_body(self)
                headers = {k.lower(): v for k, v in self.headers.items()}
                collector.requests.append((self.path, headers, raw))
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
