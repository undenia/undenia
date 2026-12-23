# SPDX-License-Identifier: Apache-2.0
"""The fake upstreams answer like the real protocols the tests rely on."""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest

import fakes
import harness


def call(
    port: int,
    path: str,
    doc: Any = None,
    method: str = "POST",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = None if doc is None else json.dumps(doc).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


@pytest.fixture
def servers() -> Iterator[dict[str, Any]]:
    out = {
        "openai": fakes.openai_server(),
        "mcp": fakes.mcp_server(),
        "a2a": fakes.a2a_server(),
        "otlp": fakes.otlp_server(),
    }
    yield out
    for server, _ in out.values():
        server.shutdown()
        server.server_close()


def test_openai(servers: dict[str, Any]) -> None:
    server, rec = servers["openai"]
    port = server.server_port
    status, _, body = call(port, "/v1/chat/completions", {"model": "m", "messages": []})
    assert status == 200
    assert json.loads(body)["choices"][0]["message"]["content"] == fakes.MARKS["completion"]
    status, headers, body = call(port, "/v1/chat/completions", {"model": "m", "stream": True})
    assert headers["content-type"] == "text/event-stream"
    text = body.decode()
    assert text.endswith("data: [DONE]\n\n")
    pieces = [
        json.loads(ln[6:])["choices"][0]["delta"].get("content", "")
        for ln in text.splitlines()
        if ln.startswith("data: {")
    ]
    assert "".join(pieces) == fakes.MARKS["stream"]
    status, _, body = call(port, "/v1/chat/completions", {"model": fakes.FAILING_MODEL})
    assert status == 500
    assert call(port, "/v1/other", {})[0] == 404
    assert len(rec.bodies("/chat/completions")) == 3


def test_mcp(servers: dict[str, Any]) -> None:
    server, rec = servers["mcp"]
    port = server.server_port
    c = harness.Client(f"http://127.0.0.1:{port}")
    init = c.mcp_initialize("/mcp")
    assert init["result"]["serverInfo"]["name"] == "fake-billing"
    assert c.session == "fake-session-1"
    assert c.mcp("/mcp", "ping")["result"] == {}
    assert len(c.mcp("/mcp", "tools/list")["result"]["tools"]) == 3
    ok = c.call_tool("/mcp", "lookup_invoice", {"invoice_id": "x"})
    assert ok["result"]["content"][0]["text"] == fakes.MARKS["tool_result"]
    assert c.call_tool("/mcp", "charge_card", {})["result"]["isError"] is True
    assert c.call_tool("/mcp", "refund_payment", {})["result"]["isError"] is False
    assert c.call_tool("/mcp", "nope", {})["error"]["code"] == -32602
    assert c.mcp("/mcp", "resources/list")["error"]["code"] == -32601
    assert call(port, "/mcp", method="GET")[0] == 405
    assert call(port, "/mcp", method="DELETE")[0] == 200
    assert any(b"notifications/initialized" in b for b in rec.bodies("/mcp"))


def test_a2a(servers: dict[str, Any]) -> None:
    server, _ = servers["a2a"]
    port = server.server_port
    status, _, body = call(port, "/.well-known/agent-card.json", method="GET")
    assert status == 200 and json.loads(body)["name"] == "fake-planner"
    c = harness.Client(f"http://127.0.0.1:{port}")
    status, answer = c.a2a_send("/", "hello", "ctx-1")
    assert answer["result"]["status"]["state"] == "completed"
    assert answer["result"]["contextId"] == "ctx-1"
    status, _, body = call(port, "/", {"jsonrpc": "2.0", "id": 1, "method": "tasks/get"})
    assert json.loads(body)["error"]["code"] == -32601


def test_otlp_keeps_decompressed_bodies(servers: dict[str, Any]) -> None:
    server, rec = servers["otlp"]
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}/v1/traces",
        data=gzip.compress(b"payload"),
        headers={"content-encoding": "gzip", "authorization": "Bearer t"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        assert r.status == 200
    assert rec.bodies("/v1/traces") == [b"payload"]
    assert rec.requests[0][2]["authorization"] == "Bearer t"


def test_parse_jsonrpc() -> None:
    assert harness.parse_jsonrpc(b'{"id": 1, "result": {}}', 1) == {"id": 1, "result": {}}
    sse = b'event: message\ndata: {"id": 2, "result": 1}\n\ndata:\n'
    assert harness.parse_jsonrpc(sse, 2)["result"] == 1
    with pytest.raises(RuntimeError, match="no JSON-RPC answer"):
        harness.parse_jsonrpc(b'data: {"id": 3}\n', 4)


def test_merge_and_overlay() -> None:
    merged = harness.merge(
        {"config": {"a": 1, "b": {"c": 2}}, "x": [1]}, {"config": {"b": {"d": 3}}, "x": [2]}
    )
    assert merged == {"config": {"a": 1, "b": {"c": 2, "d": 3}}, "x": [2]}
    overlay = harness.test_overlay(1, 2, 3)["config"]
    assert overlay["enableIpv6"] is False
    assert overlay["readinessAddr"] == "127.0.0.1:2"
