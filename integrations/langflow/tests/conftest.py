# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: paths, the gateway binaries, Langflow, a fake OTLP endpoint."""

from __future__ import annotations

import gzip
import importlib.util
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
for extra in (ROOT / "examples", ROOT / "e2e", HERE):
    sys.path.insert(0, str(extra))

import fake_provider  # noqa: E402
import harness  # noqa: E402

LANGFLOW = importlib.util.find_spec("langflow") is not None
PROVIDER_KEY = "provider-key-TEST-0002"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if LANGFLOW:
        return
    skip = pytest.mark.skip(reason="Langflow not installed (uv pip install langflow==<release>)")
    for item in items:
        if "langflow" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def bins() -> Path:
    found = harness.bin_dir()
    if found is None:
        pytest.skip("undenia-gateway / undenia-verify not built (set UNDENIA_BIN_DIR)")
    return found


class Collector:
    """A local OTLP/HTTP endpoint: records requests, answers ``status`` after ``delay`` s."""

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
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="session")
def mcp_port() -> Iterator[int]:
    """The fake MCP server (Streamable HTTP), for the whole session."""
    port = harness.free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "e2e" / "fake_mcp.py"), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    fake_provider.wait_port(port)
    yield port
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="session")
def provider() -> Iterator[fake_provider.Server]:
    server = fake_provider.start(harness.free_port(), expected_key=PROVIDER_KEY)
    yield server
    server.shutdown()


def reset(provider: fake_provider.Server) -> None:
    provider.state.update(answer=fake_provider.ANSWER_TEXT, args=fake_provider.TOOL_ARGS)
    provider.calls.clear()
