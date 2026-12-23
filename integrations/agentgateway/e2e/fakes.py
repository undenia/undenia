# SPDX-License-Identifier: Apache-2.0
"""Fake upstreams for the agentgateway tests: no network, no provider key.

All servers listen on loopback, in a daemon thread, and keep what they
received so the tests can check what agentgateway (or undenia-gateway behind
it) forwarded:

- :func:`openai_server`: an OpenAI-compatible ``/v1/chat/completions``
  (plain, streamed, and a model that fails with ``500``);
- :func:`mcp_server`: a Streamable HTTP MCP server (JSON responses, one
  session) with a tool that answers, a tool that fails (``isError``) and a
  JSON-RPC error for unknown tools;
- :func:`a2a_server`: an A2A agent (agent card, ``message/send`` answering a
  completed task, an error for other methods);
- :func:`otlp_server`: an OTLP/HTTP endpoint that keeps every trace and log
  request (decompressed), standing for a tracing backend.

Every answer carries :data:`MARKS` strings, so the tests can prove none of
them reaches the Undenia chain in clear.
"""

from __future__ import annotations

import gzip
import json
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Content placed in requests and answers; none of it may reach the chain.
MARKS = {
    "completion": "fake-completion-text-7f3a",
    "stream": "fake-streamed-text-91c2",
    "tool_result": "invoice INV-2207 paid by jane.doe@example.com",
    "tool_error": "card declined for account 4111-0000-fake",
    "rpc_error": "no tool named nonexistent-secret-9d1e",
    "a2a_answer": "fake-a2a-artifact-text-4b8e",
    "provider_error": "upstream exploded with secret-trace-55aa",
}

FAILING_MODEL = "broken-model"


@dataclass
class Recorder:
    """Requests one fake server received: ``(method, path, headers, body)``."""

    requests: list[tuple[str, str, dict[str, str], bytes]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, method: str, path: str, headers: dict[str, str], body: bytes) -> None:
        with self.lock:
            self.requests.append((method, path, headers, body))

    def bodies(self, path_suffix: str = "") -> list[bytes]:
        with self.lock:
            return [b for _, p, _, b in self.requests if p.endswith(path_suffix)]


Handler = Callable[[BaseHTTPRequestHandler, str, bytes], None]


class _Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    recorder: Recorder
    route: Handler

    def log_message(self, *args: Any) -> None:
        return

    def _body(self) -> bytes:
        raw = self.rfile.read(int(self.headers.get("content-length", "0") or "0"))
        if self.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        return raw

    def _handle(self) -> None:
        body = self._body() if self.command in ("POST", "PUT") else b""
        headers = {k.lower(): v for k, v in self.headers.items()}
        self.recorder.add(self.command, self.path, headers, body)
        type(self).route(self, self.command, body)

    do_GET = _handle  # noqa: N815
    do_POST = _handle  # noqa: N815
    do_DELETE = _handle  # noqa: N815


def send(
    h: BaseHTTPRequestHandler,
    status: int,
    body: bytes = b"",
    ctype: str = "application/json",
    headers: dict[str, str] | None = None,
) -> None:
    h.send_response(status)
    h.send_header("content-type", ctype)
    h.send_header("content-length", str(len(body)))
    for k, v in (headers or {}).items():
        h.send_header(k, v)
    h.end_headers()
    h.wfile.write(body)


def send_json(h: BaseHTTPRequestHandler, status: int, doc: Any, **kw: Any) -> None:
    send(h, status, json.dumps(doc).encode(), **kw)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        # agentgateway closes pooled connections at shutdown: not an error here.
        return


def serve(route: Handler) -> tuple[ThreadingHTTPServer, Recorder]:
    """Start ``route`` on a loopback port; returns the server and its recorder."""
    recorder = Recorder()
    handler = type("Fake", (_Base,), {"recorder": recorder, "route": staticmethod(route)})
    server = _Server(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, recorder


# --- OpenAI-compatible provider ----------------------------------------------


def _openai(h: BaseHTTPRequestHandler, method: str, body: bytes) -> None:
    if method != "POST" or not h.path.endswith("/chat/completions"):
        send_json(h, 404, {"error": {"message": "not found"}})
        return
    req = json.loads(body or b"{}")
    model = req.get("model", "")
    if model == FAILING_MODEL:
        send_json(h, 500, {"error": {"message": MARKS["provider_error"], "type": "server_error"}})
        return
    usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    if req.get("stream"):
        chunks = []
        for i, piece in enumerate((MARKS["stream"][:8], MARKS["stream"][8:])):
            chunks.append(
                {
                    "id": "chatcmpl-fake-stream",
                    "object": "chat.completion.chunk",
                    "created": 1700000000,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": piece}
                            if i == 0
                            else {"content": piece},
                            "finish_reason": None,
                        }
                    ],
                }
            )
        chunks.append(
            {
                "id": "chatcmpl-fake-stream",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": usage,
            }
        )
        data = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
        data += b"data: [DONE]\n\n"
        send(h, 200, data, ctype="text/event-stream")
        return
    send_json(
        h,
        200,
        {
            "id": "chatcmpl-fake-1",
            "object": "chat.completion",
            "created": 1700000000,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": MARKS["completion"]},
                    "finish_reason": "stop",
                }
            ],
            "usage": usage,
        },
    )


def openai_server() -> tuple[ThreadingHTTPServer, Recorder]:
    return serve(_openai)


# --- MCP (Streamable HTTP) ---------------------------------------------------

TOOLS = [
    {
        "name": "lookup_invoice",
        "description": "Look up an invoice",
        "inputSchema": {"type": "object", "properties": {"invoice_id": {"type": "string"}}},
    },
    {
        "name": "charge_card",
        "description": "Charge a card",
        "inputSchema": {"type": "object", "properties": {"amount": {"type": "number"}}},
    },
    {
        "name": "refund_payment",
        "description": "Refund a payment (denied by the Undenia policy in the tests)",
        "inputSchema": {"type": "object", "properties": {"amount": {"type": "number"}}},
    },
]


def _rpc_result(rid: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _mcp(h: BaseHTTPRequestHandler, method: str, body: bytes) -> None:
    session = {"mcp-session-id": "fake-session-1"}
    if method == "GET":
        send(h, 405, b"", headers={"allow": "POST, DELETE"})
        return
    if method == "DELETE":
        send(h, 200, b"")
        return
    msg = json.loads(body or b"{}")
    if "id" not in msg:  # notification
        send(h, 202, b"", headers=session)
        return
    rid, name = msg["id"], msg.get("method")
    params = msg.get("params") or {}
    if name == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "fake-billing", "version": "1.0.0"},
        }
        send_json(h, 200, _rpc_result(rid, result), headers=session)
    elif name == "ping":
        send_json(h, 200, _rpc_result(rid, {}), headers=session)
    elif name == "tools/list":
        send_json(h, 200, _rpc_result(rid, {"tools": TOOLS}), headers=session)
    elif name == "tools/call" and params.get("name") == "lookup_invoice":
        result = {"content": [{"type": "text", "text": MARKS["tool_result"]}], "isError": False}
        send_json(h, 200, _rpc_result(rid, result), headers=session)
    elif name == "tools/call" and params.get("name") == "charge_card":
        result = {"content": [{"type": "text", "text": MARKS["tool_error"]}], "isError": True}
        send_json(h, 200, _rpc_result(rid, result), headers=session)
    elif name == "tools/call" and params.get("name") == "refund_payment":
        result = {"content": [{"type": "text", "text": "refunded"}], "isError": False}
        send_json(h, 200, _rpc_result(rid, result), headers=session)
    elif name == "tools/call":
        err = {"code": -32602, "message": MARKS["rpc_error"]}
        send_json(h, 200, {"jsonrpc": "2.0", "id": rid, "error": err}, headers=session)
    else:
        err = {"code": -32601, "message": "method not found"}
        send_json(h, 200, {"jsonrpc": "2.0", "id": rid, "error": err}, headers=session)


def mcp_server() -> tuple[ThreadingHTTPServer, Recorder]:
    return serve(_mcp)


# --- A2A agent -----------------------------------------------------------------


def _a2a(h: BaseHTTPRequestHandler, method: str, body: bytes) -> None:
    host = h.headers.get("host", "127.0.0.1")
    if method == "GET" and h.path.endswith(("/.well-known/agent-card.json", "agent.json")):
        send_json(
            h,
            200,
            {
                "name": "fake-planner",
                "description": "A fake A2A agent",
                "url": f"http://{host}/",
                "version": "1.0.0",
                "protocolVersion": "0.3.0",
                "capabilities": {"streaming": False},
                "defaultInputModes": ["text"],
                "defaultOutputModes": ["text"],
                "skills": [{"id": "plan", "name": "Plan", "description": "Plans", "tags": []}],
            },
        )
        return
    msg = json.loads(body or b"{}")
    rid = msg.get("id")
    if msg.get("method") == "message/send":
        context = (msg.get("params") or {}).get("message", {}).get("contextId") or "ctx-fake-1"
        task = {
            "kind": "task",
            "id": str(uuid.uuid4()),
            "contextId": context,
            "status": {"state": "completed"},
            "artifacts": [
                {"artifactId": "a1", "parts": [{"kind": "text", "text": MARKS["a2a_answer"]}]}
            ],
        }
        send_json(h, 200, _rpc_result(rid, task))
        return
    err = {"code": -32601, "message": "Method not found"}
    send_json(h, 200, {"jsonrpc": "2.0", "id": rid, "error": err})


def a2a_server() -> tuple[ThreadingHTTPServer, Recorder]:
    return serve(_a2a)


# --- OTLP/HTTP backend -----------------------------------------------------------


def _otlp(h: BaseHTTPRequestHandler, method: str, body: bytes) -> None:
    send(h, 200, b"", ctype="application/x-protobuf")


def otlp_server() -> tuple[ThreadingHTTPServer, Recorder]:
    """OTLP/HTTP endpoint keeping each request (``recorder.bodies('/v1/traces')``)."""
    return serve(_otlp)
