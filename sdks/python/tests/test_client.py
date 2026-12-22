# SPDX-License-Identifier: Apache-2.0
"""Client: sanitizing, queueing, retries and transports."""

from __future__ import annotations

import asyncio
import datetime as dt
import http.server
import json
import os
import secrets
import socket
import ssl
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from undenia.client import (
    Client,
    HttpsTransport,
    NamedPipeTransport,
    TransportError,
    UnixSocketTransport,
    content_sha256,
    sanitize_data,
    transport_from_endpoint,
)
from undenia.encoding import sha256_b64url
from undenia.integrations import trace_llm, trace_tool
from undenia.jcs import canonicalize


class Recorder:
    """In-memory transport that can fail a given number of times."""

    def __init__(self, failures: int = 0, *, retryable: bool = True, delay: float = 0.0) -> None:
        self.failures = failures
        self.retryable = retryable
        self.delay = delay
        self.batches: list[list[bytes]] = []
        self.calls = 0

    def send(self, batch: list[bytes]) -> None:
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.failures > 0:
            self.failures -= 1
            raise TransportError("boom", retryable=self.retryable)
        self.batches.append(list(batch))

    def events(self) -> list[dict[str, Any]]:
        return [json.loads(item) for batch in self.batches for item in batch]


def make(transport: Any, **kwargs: Any) -> Client:
    options: dict[str, Any] = {"flush_interval": 0.01, "backoff_base": 0.001, "backoff_max": 0.01}
    options.update(kwargs)
    return Client(agent_id="agent-7", agent_name="Agent 7", transport=transport, **options)


# --- sanitizing -------------------------------------------------------------------


def test_sanitize_hashes_sensitive_members() -> None:
    clean = sanitize_data(
        {
            "prompt": "my secret prompt",
            "Messages": [{"role": "user", "content": "hi"}],
            "nested": {"body": b"raw", "fine": 1, "blob": b"\x00\x01"},
            "model": "m",
            "ratio": 0.5,
            "big": 2**60,
            "list": [1.25, "x", None, True],
        }
    )
    assert "prompt" not in clean
    assert clean["prompt_sha256"] == sha256_b64url("my secret prompt")
    assert clean["Messages_sha256"] == sha256_b64url(
        canonicalize([{"role": "user", "content": "hi"}])
    )
    assert clean["nested"] == {
        "body_sha256": sha256_b64url(b"raw"),
        "fine": 1,
        "blob_sha256": sha256_b64url(b"\x00\x01"),
    }
    assert clean["ratio"] == "0.5"
    assert clean["big"] == str(2**60)
    assert clean["list"] == ["1.25", "x", None, True]
    serialized = canonicalize(clean).decode()
    assert "secret" not in serialized and "hi" not in serialized


def test_sanitize_truncates_and_rejects() -> None:
    clean = sanitize_data({"path": "x" * 70_000})
    assert clean["truncated"] is True
    assert len(clean["path"]) == 64 * 1024
    with pytest.raises(TypeError):
        sanitize_data({"when": dt.datetime.now(dt.timezone.utc)})
    with pytest.raises(TypeError):
        sanitize_data({1: "x"})  # type: ignore[dict-item]
    deep: dict[str, Any] = {}
    for _ in range(40):
        deep = {"a": deep}
    with pytest.raises(ValueError, match="deeply"):
        sanitize_data(deep)


def test_content_sha256() -> None:
    assert content_sha256(b"abc") == sha256_b64url(b"abc")
    assert content_sha256("abc") == sha256_b64url(b"abc")
    assert content_sha256({"b": 1, "a": [0.5]}) == sha256_b64url(b'{"a":["0.5"],"b":1}')


# --- client -----------------------------------------------------------------------


def test_emit_and_helpers() -> None:
    rec = Recorder()
    with make(rec) as client:
        assert client.llm_request(
            provider="anthropic", model="m1", request_id="r1", body='{"prompt":"x"}', tokens_in=3
        )
        client.llm_response(
            provider="anthropic", model="m1", request_id="r1", body="answer", tokens_out=5
        )
        client.mcp_call(server="fs", tool="read", call_id="c1", args={"path": "/etc/passwd"})
        client.mcp_result(server="fs", tool="read", call_id="c1", args={}, result="root:x:0:0")
        client.approval_requested(request_id="a1", action="deploy")
        client.approval_decided(request_id="a1", action="deploy", approver="alice", decision="yes")
        client.emit("custom.kind", {"prompt": "hidden"})
    events = rec.events()
    assert [e["kind"] for e in events] == [
        "llm.request",
        "llm.response",
        "mcp.call",
        "mcp.result",
        "approval.requested",
        "approval.decided",
        "custom.kind",
    ]
    for event in events:
        assert event["v"] == 1 and event["type"] == "declared"
        assert event["agent"] == {"id": "agent-7", "name": "Agent 7"}
        assert event["sdk"]["name"] == "undenia-python"
    assert events[0]["data"]["body_sha256"] == sha256_b64url('{"prompt":"x"}')
    assert events[0]["data"]["tokens_in"] == 3
    assert events[2]["data"]["args_sha256"] == content_sha256({"path": "/etc/passwd"})
    assert events[3]["data"]["result_sha256"] == sha256_b64url("root:x:0:0")
    assert events[4]["data"]["decision"] == "pending"
    assert events[6]["data"] == {"prompt_sha256": sha256_b64url("hidden")}
    wire = b"".join(item for batch in rec.batches for item in batch)
    for secret in (b"/etc/passwd", b"root:x", b"hidden", b"answer"):
        assert secret not in wire
    assert client.stats.sent == 7


def test_retry_then_success() -> None:
    rec = Recorder(failures=2)
    errors: list[str] = []
    client = make(rec, on_error=errors.append)
    client.emit("x.y", {})
    assert client.flush(5)
    assert client.stats.sent == 1 and rec.calls == 3
    assert errors == ["boom", "boom"]
    client.close()


def test_retries_are_bounded() -> None:
    rec = Recorder(failures=100)
    client = make(rec, max_retries=3)
    client.emit("x.y", {})
    assert client.flush(5)
    stats = client.stats
    assert stats.dropped_after_retries == 1 and stats.sent == 0
    assert rec.calls == 4
    assert stats.last_error == "boom"
    client.close()


def test_non_retryable_drops_immediately() -> None:
    rec = Recorder(failures=1, retryable=False)
    client = make(rec)
    client.emit("x.y", {})
    client.flush(5)
    assert rec.calls == 1 and client.stats.dropped_after_retries == 1
    client.close()


def test_unexpected_transport_exception_is_contained() -> None:
    class Broken:
        def send(self, batch: list[bytes]) -> None:
            raise RuntimeError("bug")

    client = make(Broken(), max_retries=1, on_error=lambda m: 1 / 0)
    client.emit("x.y", {})
    client.flush(5)
    assert client.stats.dropped_after_retries == 1
    assert client.stats.last_error == "transport failed: RuntimeError"
    client.close()


def test_bounded_queue_drops_newest() -> None:
    rec = Recorder(delay=0.2)
    client = make(rec, queue_size=3, batch_size=1)
    results = [client.emit("x.y", {"i": i}) for i in range(10)]
    assert results.count(False) >= 6
    client.flush(10)
    stats = client.stats
    assert stats.dropped_queue_full == results.count(False)
    assert stats.sent == results.count(True)
    client.close()


def test_batching() -> None:
    rec = Recorder()
    client = make(rec, batch_size=4, flush_interval=10)
    for i in range(8):
        client.emit("x.y", {"i": i})
    assert client.flush(5)
    assert all(len(b) <= 4 for b in rec.batches)
    assert sum(len(b) for b in rec.batches) == 8
    client.close()


def test_closed_client_rejects_and_oversized_rejected() -> None:
    rec = Recorder()
    client = make(rec)
    client.close()
    client.close()
    assert not client.emit("x.y", {})
    assert client.stats.rejected == 1
    other = make(rec)
    assert not other.emit("x.y", {"items": ["y" * 60_000] * 20})
    assert other.stats.rejected == 1
    other.close()


def test_flush_timeout() -> None:
    rec = Recorder(delay=0.5)
    client = make(rec)
    client.emit("x.y", {})
    assert not client.flush(0.05)
    client.close(2)


def test_client_argument_validation() -> None:
    rec = Recorder()
    with pytest.raises(ValueError, match="agent_id"):
        Client(agent_id="", transport=rec)
    with pytest.raises(ValueError, match="range"):
        Client(agent_id="a", transport=rec, queue_size=0)
    with pytest.raises(ValueError, match="timing"):
        Client(agent_id="a", transport=rec, timeout=0)
    client = make(rec)
    with pytest.raises(ValueError, match="kind"):
        client.emit("", {})
    client.close()


def test_endpoint_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNDENIA_ENDPOINT", "unix:///tmp/undenia-test.sock")
    client = Client(agent_id="a")
    assert isinstance(client._transport, UnixSocketTransport)
    assert client._transport.path == "/tmp/undenia-test.sock"
    client.close()


def test_transport_from_endpoint() -> None:
    assert isinstance(transport_from_endpoint("unix:///run/x.sock"), UnixSocketTransport)
    pipe = transport_from_endpoint("pipe://undenia-sdk")
    assert isinstance(pipe, NamedPipeTransport) and pipe.path == "\\\\.\\pipe\\undenia-sdk"
    assert isinstance(transport_from_endpoint("\\\\.\\pipe\\x"), NamedPipeTransport)
    https = transport_from_endpoint("https://gw.example:8443/base/")
    assert isinstance(https, HttpsTransport)
    assert (https.host, https.port, https.path) == ("gw.example", 8443, "/base/v1/declared")
    for bad in ["http://gw.example", "ftp://x", "gw.example"]:
        with pytest.raises(ValueError, match=r"https|endpoint"):
            transport_from_endpoint(bad)
    with pytest.raises(ValueError, match="credentials"):
        HttpsTransport("https://user:pw@gw.example")


# --- transports -------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix sockets only")
def test_unix_socket_transport() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "sdk.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen(1)
        received: list[bytes] = []

        server.settimeout(0.5)

        def accept() -> None:
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    chunks = []
                    while chunk := conn.recv(65536):
                        chunks.append(chunk)
                    received.append(b"".join(chunks))

        thread = threading.Thread(target=accept)
        thread.start()
        client = Client(f"unix://{path}", agent_id="a", flush_interval=0.01)
        client.emit("x.y", {"n": 1})
        client.emit("x.z", {"n": 2})
        assert client.close(5)
        thread.join(5)
        server.close()
        lines = b"".join(received).split(b"\n")
        assert lines[-1] == b""
        assert [json.loads(line)["kind"] for line in lines[:-1]] == ["x.y", "x.z"]


def test_unix_socket_missing_is_retryable(tmp_path: Path) -> None:
    transport = UnixSocketTransport(str(tmp_path / "absent.sock"), timeout=0.2)
    with pytest.raises(TransportError) as info:
        transport.send([b"{}"])
    assert info.value.retryable


def test_named_pipe_transport_writes(tmp_path: Path) -> None:
    # On POSIX a regular file stands in for the pipe: the transport only opens and writes.
    target = tmp_path / "pipe"
    transport = NamedPipeTransport("\\\\.\\pipe\\x")
    transport.path = str(target)
    transport.send([b'{"a":1}', b"{}"])
    assert target.read_bytes() == b'{"a":1}\n{}\n'
    transport.path = str(tmp_path / "missing" / "pipe")
    with pytest.raises(TransportError):
        transport.send([b"{}"])


def _self_signed(tmp: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp / "cert.pem", tmp / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.fixture
def https_server(tmp_path: Path) -> Iterator[tuple[int, Path, list[Any], list[int]]]:
    cert, key = _self_signed(tmp_path)
    received: list[Any] = []
    statuses: list[int] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(length))
            received.append(
                {"path": self.path, "auth": self.headers.get("Authorization"), "body": body}
            )
            status = statuses.pop(0) if statuses else 202
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1], cert, received, statuses
    server.shutdown()
    server.server_close()


def test_https_transport(https_server: tuple[int, Path, list[Any], list[int]]) -> None:
    port, cert, received, statuses = https_server
    context = ssl.create_default_context(cafile=str(cert))
    token = secrets.token_urlsafe(16)
    transport = HttpsTransport(f"https://localhost:{port}", token=token, ssl_context=context)
    statuses.extend([503])
    client = make(transport)
    client.emit("x.y", {"n": 1})
    assert client.flush(10)
    assert client.stats.sent == 1
    assert len(received) == 2  # one 503 then success
    assert received[-1]["path"] == "/v1/declared"
    assert received[-1]["auth"] == f"Bearer {token}"
    assert received[-1]["body"]["events"][0]["kind"] == "x.y"
    client.close()
    statuses.append(400)
    with pytest.raises(TransportError) as info:
        transport.send([b"{}"])
    assert not info.value.retryable


def test_https_rejects_untrusted_certificate(
    https_server: tuple[int, Path, list[Any], list[int]],
) -> None:
    port, _, received, _ = https_server
    transport = HttpsTransport(f"https://localhost:{port}", timeout=2)
    with pytest.raises(TransportError) as info:
        transport.send([b"{}"])
    assert info.value.retryable
    assert received == []


def test_https_env_ca(
    https_server: tuple[int, Path, list[Any], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    port, cert, received, _ = https_server
    monkeypatch.setenv("UNDENIA_CA_FILE", str(cert))
    HttpsTransport(f"https://localhost:{port}").send([b"{}"])
    assert received[-1]["auth"] is None


# --- integrations -----------------------------------------------------------------


def test_trace_llm() -> None:
    rec = Recorder()
    client = make(rec)
    with trace_llm(client, provider="openai", model="m", request={"messages": ["hi"]}) as call:
        call.set_response("hello", tokens_in=4, tokens_out=2)
    with pytest.raises(KeyError), trace_llm(client, provider="openai", model="m", request="x"):
        raise KeyError("user data")
    client.flush(5)
    events = rec.events()
    assert [e["kind"] for e in events] == [
        "llm.request",
        "llm.response",
        "llm.request",
        "llm.response",
    ]
    assert events[0]["data"]["request_id"] == events[1]["data"]["request_id"]
    assert events[1]["data"]["body_sha256"] == sha256_b64url("hello")
    assert events[1]["data"]["tokens_out"] == 2
    assert events[3]["data"]["error"] == "KeyError"
    assert b"user data" not in b"".join(i for b in rec.batches for i in b)
    client.close()


def test_trace_tool_sync_and_async() -> None:
    rec = Recorder()
    client = make(rec)

    @trace_tool(client, server="fs")
    def read(path: str, *, mode: str = "r") -> str:
        return f"content of {path}"

    @trace_tool(client, server="fs", tool="fail")
    def fail() -> None:
        raise ValueError("secret detail")

    @trace_tool(client, server="web")
    async def fetch(url: str) -> dict[str, Any]:
        return {"status": 200, "obj": object()}

    assert read("/a") == "content of /a"
    with pytest.raises(ValueError, match="secret"):
        fail()
    result = asyncio.run(fetch("https://x"))
    assert result["status"] == 200

    @trace_tool(client, server="web")
    async def broken() -> None:
        raise OSError("nope")

    with pytest.raises(OSError, match="nope"):
        asyncio.run(broken())
    client.flush(5)
    events = rec.events()
    kinds = [(e["kind"], e["data"]["tool"]) for e in events]
    assert kinds == [
        ("mcp.call", "read"),
        ("mcp.result", "read"),
        ("mcp.call", "fail"),
        ("mcp.result", "fail"),
        ("mcp.call", "fetch"),
        ("mcp.result", "fetch"),
        ("mcp.call", "broken"),
        ("mcp.result", "broken"),
    ]
    assert events[0]["data"]["args_sha256"] == content_sha256({"path": "/a", "mode": "r"})
    assert events[1]["data"]["result_sha256"] == sha256_b64url("content of /a")
    assert events[3]["data"]["error"] == "ValueError"
    assert events[0]["data"]["call_id"] == events[1]["data"]["call_id"]
    wire = b"".join(i for b in rec.batches for i in b)
    assert b"secret detail" not in wire and b"content of" not in wire
    client.close()


def test_trace_tool_survives_client_failure() -> None:
    rec = Recorder()
    client = make(rec)
    client.close()  # emits are rejected, the tool still runs

    @trace_tool(client, server="s")
    def add(a: int, b: int) -> int:
        return a + b

    assert add(1, 2) == 3

    @trace_tool(client, server="s")
    def weird(*args: Any) -> int:
        return len(args)

    assert weird(1, {2: 3}, [object()]) == 3


def test_send_now() -> None:
    class Flaky:
        def __init__(self) -> None:
            self.batches: list[list[bytes]] = []
            self.fail = False

        def send(self, batch: list[bytes]) -> None:
            if self.fail:
                raise TransportError("down", retryable=True)
            self.batches.append(batch)

    transport = Flaky()
    errors: list[str] = []
    client = Client(agent_id="a", transport=transport, on_error=errors.append)
    assert client.send_now("llm.request", {"messages": ["secret"], "model": "m"})
    assert len(transport.batches) == 1 and len(transport.batches[0]) == 1
    sent = json.loads(transport.batches[0][0])
    assert sent["kind"] == "llm.request" and "messages_sha256" in sent["data"]
    assert client.stats.sent == 1 and client.stats.queued == 0
    transport.fail = True
    assert not client.send_now("llm.request", {"model": "m"})
    assert client.stats.dropped_after_retries == 1 and errors == ["down"]
    client.close()
    assert not client.send_now("llm.request", {"model": "m"})
    assert client.stats.rejected == 1
    with pytest.raises(ValueError, match="kind"):
        client.send_now("", {})
