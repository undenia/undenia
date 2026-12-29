# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider and a fake MCP server, on loopback.

Both repeat what they receive, so that the text of a request is also the text
of its answer: one search in the export covers both directions.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

FAIL = "please-fail"  # a prompt with this text gets an error 500
PROVIDER_ERROR = "CANARY-provider-error-55aa"
MODELS = ["gpt-5-mini"]
TOOLS = ["lookup_invoice", "charge_card"]


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.seen: list[bytes] = []  # every request body

    def handle_error(self, request: Any, client_address: Any) -> None:
        return  # connections that AutoGPT drops when it stops


def _serve(answer: Callable[[BaseHTTPRequestHandler, dict[str, Any]], None]) -> Server:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path.endswith("/models"):
                data = [{"id": m, "object": "model", "owned_by": "openai"} for m in MODELS]
                send(self, 200, json.dumps({"object": "list", "data": data}).encode())
            else:
                send(self, 405, b"")

        def do_DELETE(self) -> None:
            send(self, 200, b"")

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length", "0") or "0"))
            server.seen.append(raw)
            answer(self, json.loads(raw or b"{}"))

    server = Server(Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def send(h: BaseHTTPRequestHandler, status: int, body: bytes, kind: str = "json") -> None:
    h.send_response(status)
    h.send_header("content-type", {"json": "application/json", "sse": "text/event-stream"}[kind])
    h.send_header("content-length", str(len(body)))
    h.send_header("mcp-session-id", "fake-session-1")
    h.end_headers()
    h.wfile.write(body)


def claude(req: dict[str, Any]) -> dict[str, Any]:
    """The answer of the Anthropic Messages API, not streamed."""
    content = req["messages"][-1]["content"]
    prompt = content if isinstance(content, str) else content[-1]["text"]
    return {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": req["model"],
        "content": [{"type": "text", "text": f"answer: {prompt}"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 7},
    }


def response(req: dict[str, Any]) -> dict[str, Any]:
    """The answer of the OpenAI Responses API, not streamed."""
    given = req["input"]
    prompt = given if isinstance(given, str) else given[-1]["content"]
    part = {"type": "output_text", "text": f"answer: {prompt}", "annotations": []}
    item = {"type": "message", "id": "msg_fake", "role": "assistant", "status": "completed"}
    return {
        "id": "resp_fake",
        "object": "response",
        "created_at": 1700000000,
        "status": "completed",
        "model": req["model"],
        "output": [{**item, "content": [part]}],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 11,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 7,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 18,
        },
    }


def provider(key: str) -> Server:
    """The OpenAI and Anthropic APIs that AutoGPT calls: chat, responses, embeddings, messages."""

    def answer(h: BaseHTTPRequestHandler, req: dict[str, Any]) -> None:
        claimed = h.headers.get("x-api-key") or h.headers.get("authorization")
        if claimed not in (key, f"Bearer {key}"):
            send(h, 401, json.dumps({"error": {"message": "bad provider key"}}).encode())
            return
        model = req.get("model", "")
        if FAIL in json.dumps(req):
            error = {"message": PROVIDER_ERROR, "type": "server_error"}
            send(h, 500, json.dumps({"type": "error", "error": error}).encode())
            return
        if h.path == "/v1/messages":
            send(h, 200, json.dumps(claude(req)).encode())
            return
        if h.path == "/v1/responses":
            send(h, 200, json.dumps(response(req)).encode())
            return
        if h.path == "/v1/embeddings":
            given = req["input"]
            count = 1 if isinstance(given, str) or isinstance(given[0], int) else len(given)
            data = [
                {"object": "embedding", "index": i, "embedding": [0.01] * 1536}
                for i in range(count)
            ]
            usage = {"prompt_tokens": 11, "total_tokens": 11}
            doc = {"object": "list", "model": model, "data": data, "usage": usage}
            send(h, 200, json.dumps(doc).encode())
            return
        messages = req["messages"]
        prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        text = f"answer: {prompt}"
        usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        base = {"id": "chatcmpl-fake", "created": 1700000000, "model": model}
        if not req.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": text}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            doc = {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
            send(h, 200, json.dumps(doc).encode())
            return
        base["object"] = "chat.completion.chunk"
        deltas: list[tuple[dict[str, Any], str | None]] = [
            ({"role": "assistant", "content": text[:9]}, None),
            ({"content": text[9:]}, None),
            ({}, "stop"),
        ]
        chunks: list[dict[str, Any]] = [
            {**base, "choices": [{"index": 0, "delta": d, "finish_reason": f}]} for d, f in deltas
        ]
        chunks[-1]["usage"] = usage
        out = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        send(h, 200, out.encode(), "sse")

    return _serve(answer)


def mcp_server() -> Server:
    """Streamable HTTP: ``lookup_invoice`` answers, ``charge_card`` fails (``isError``)."""

    def answer(h: BaseHTTPRequestHandler, msg: dict[str, Any]) -> None:
        if "id" not in msg:
            send(h, 202, b"")
            return
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "fake-billing", "version": "1.0.0"},
            }
        elif method == "tools/list":
            schema = {"type": "object", "properties": {"note": {"type": "string"}}}
            result = {
                "tools": [{"name": t, "description": t, "inputSchema": schema} for t in TOOLS]
            }
        elif method == "tools/call":
            text = "result: " + str((params.get("arguments") or {}).get("note"))
            failed = params["name"] == "charge_card"
            result = {"content": [{"type": "text", "text": text}], "isError": failed}
        else:
            result = {}
        doc = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        send(h, 200, json.dumps(doc).encode())

    return _serve(answer)
