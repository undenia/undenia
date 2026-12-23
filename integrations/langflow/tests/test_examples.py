# SPDX-License-Identifier: Apache-2.0
"""``examples/configure.py`` against a fake Langflow API, and ``examples/langflow.env``.

The live tests (``test_langflow.py``) run both against a real Langflow; these
cover every branch without one.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import cases
import configure
import harness

API_KEY = "langflow-api-key-test"
TOKEN = "gateway-token-test"


class FakeLangflow:
    """Variables and MCP servers endpoints of Langflow, in memory."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.variables: list[dict[str, Any]] = []
        self.mcp_status = 200
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _reply(self, status: int, body: Any) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("content-length", "0"))
                body: dict[str, Any] = json.loads(self.rfile.read(length)) if length else {}
                fake.calls.append((method, self.path, body))
                if self.headers.get("x-api-key") != API_KEY:
                    self._reply(403, {"detail": "no key"})
                elif self.path == "/api/v1/variables/" and method == "GET":
                    self._reply(200, fake.variables)
                elif self.path == "/api/v1/variables/" and method == "POST":
                    fake.variables.append({"id": f"v{len(fake.variables)}", **body})
                    self._reply(201, fake.variables[-1])
                elif self.path.startswith("/api/v1/variables/") and method == "PATCH":
                    self._reply(200, body)
                elif self.path.startswith("/api/v2/mcp/servers/"):
                    status = fake.mcp_status if method == "POST" else 200
                    self._reply(status, {} if status == 200 else {"detail": "exists"})
                else:
                    self._reply(404, {"detail": "not found"})

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

            def do_PATCH(self) -> None:
                self._handle("PATCH")

        self.server = ThreadingHTTPServer(("127.0.0.1", harness.free_port()), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def fake() -> Iterator[FakeLangflow]:
    f = FakeLangflow()
    yield f
    f.server.shutdown()


def test_configure_openai_and_mcp(fake: FakeLangflow) -> None:
    done = configure.configure(
        configure.Langflow(fake.url, API_KEY),
        "https://gw.example/",
        TOKEN,
        ["records", "github"],
        True,
    )
    assert done == [
        "OpenAI provider -> https://gw.example/openai/v1",
        "MCP server records -> https://gw.example/mcp/records",
        "MCP server github -> https://gw.example/mcp/github",
    ]
    posts = [(p, b) for m, p, b in fake.calls if m == "POST"]
    # The base URL first: Langflow checks a new key against the provider's base URL.
    assert posts[0] == (
        "/api/v1/variables/",
        {
            "name": "OPENAI_BASE_URL",
            "value": "https://gw.example/openai/v1",
            "type": "Generic",
            "default_fields": [],
        },
    )
    assert posts[1][1]["name"] == "OPENAI_API_KEY"
    assert posts[1][1]["type"] == "Credential"
    assert posts[2] == (
        "/api/v2/mcp/servers/records",
        {"url": "https://gw.example/mcp/records", "headers": {"Authorization": f"Bearer {TOKEN}"}},
    )


def test_configure_updates_what_exists(fake: FakeLangflow) -> None:
    fake.variables.append({"id": "v-old", "name": "OPENAI_API_KEY", "value": "old"})
    fake.mcp_status = 409
    configure.configure(
        configure.Langflow(fake.url, API_KEY), "https://gw", TOKEN, ["records"], True
    )
    patches = [(p, b) for m, p, b in fake.calls if m == "PATCH"]
    assert patches == [
        ("/api/v1/variables/v-old", {"id": "v-old", "value": TOKEN}),
        (
            "/api/v2/mcp/servers/records",
            {"url": "https://gw/mcp/records", "headers": {"Authorization": f"Bearer {TOKEN}"}},
        ),
    ]


def test_main_reports_langflow_errors(
    fake: FakeLangflow, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.mcp_status = 500
    monkeypatch.setenv("LANGFLOW_API_KEY", API_KEY)
    monkeypatch.setenv("UNDENIA_TOKEN", TOKEN)
    assert (
        configure.main(["--langflow", fake.url, "--gateway", "https://gw", "--mcp", "records"]) == 1
    )
    assert "Langflow answered 500" in capsys.readouterr().err


def test_main_reads_the_token_file(
    fake: FakeLangflow,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LANGFLOW_API_KEY", API_KEY)
    monkeypatch.delenv("UNDENIA_TOKEN", raising=False)
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n")
    argv = [
        "--langflow",
        fake.url,
        "--gateway",
        "https://gw",
        "--token-file",
        str(token_file),
        "--openai",
    ]
    assert configure.main(argv) == 0
    assert "OpenAI provider -> https://gw/openai/v1" in capsys.readouterr().out
    assert fake.variables[-1]["value"] == TOKEN
    # The token never travels in a URL.
    assert all(TOKEN not in path for _, path, _ in fake.calls)


@pytest.mark.parametrize(
    ("argv", "env"),
    [
        (["--gateway", "https://gw", "--mcp", "x"], {}),
        (["--gateway", "https://gw", "--mcp", "x"], {"LANGFLOW_API_KEY": API_KEY}),
        (["--gateway", "https://gw"], {"LANGFLOW_API_KEY": API_KEY, "UNDENIA_TOKEN": TOKEN}),
    ],
)
def test_main_refuses_incomplete_settings(
    argv: list[str], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("LANGFLOW_API_KEY", "UNDENIA_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as exc:
        configure.main(argv)
    assert exc.value.code == 2


def test_example_env_https() -> None:
    env = cases.example_env("https://localhost:8443", TOKEN, "svc")
    assert env["OPENAI_API_KEY"] == env["PHOENIX_API_KEY"] == TOKEN
    assert env["OPENAI_BASE_URL"] == "https://localhost:8443/openai/v1"
    assert env["PHOENIX_COLLECTOR_ENDPOINT"] == "https://localhost:8443/v1/otlp/traces#"
    assert env["LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS"] == "localhost"
    assert env["ARIZE_PHOENIX_BATCH"] == "true"
    assert env["OTEL_SERVICE_NAME"] == "svc"
    assert "LANGFLOW_SSRF_ALLOWED_HOSTS" not in env  # commented out in the example


def test_example_env_plain_http() -> None:
    env = cases.example_env("http://127.0.0.1:8787", TOKEN, "svc")
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:8787/openai/v1"
    # Langflow wants the scheme for a host that receives a key over plain HTTP.
    assert env["LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS"] == "http://127.0.0.1"
