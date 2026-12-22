# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI chat completions provider on loopback, for the end-to-end script and captures.

It asks for the tool ``lookup_clause`` when tools are offered and no tool
result is in the conversation yet, answers otherwise; model ``FAILING_MODEL``
gets HTTP 429. Streaming (SSE) is supported, with usage in the last chunk.
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

TOOL_NAME = "lookup_clause"
# Requests for this model get HTTP 429. A real model name: LlamaIndex's OpenAI
# LLM refuses model names it does not know before sending anything.
FAILING_MODEL = "gpt-4-turbo"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeOpenAI(BaseHTTPRequestHandler):
    """Chat completions: asks for the tool first, answers once the tool result is there."""

    protocol_version = "HTTP/1.1"
    # Set by `serve()`.
    answer: ClassVar[str] = "ANSWER"
    tool_arg: ClassVar[str] = "ARG"
    provider_key: ClassVar[str | None] = None
    seen_models: ClassVar[list[str]] = []

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        model = str(request.get("model"))
        self.seen_models.append(model)
        if self.provider_key and self.headers.get("authorization") != f"Bearer {self.provider_key}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        if model == FAILING_MODEL:
            self._json(429, {"error": {"message": "rate limited", "type": "rate_limit"}})
            return
        has_tool_result = any(m.get("role") == "tool" for m in request.get("messages", []))
        wants_tool = bool(request.get("tools")) and not has_tool_result
        message: dict[str, Any] = {"role": "assistant", "content": self.answer}
        finish = "stop"
        if wants_tool:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_e2e_{len(self.seen_models)}",
                        "type": "function",
                        "function": {
                            "name": TOOL_NAME,
                            "arguments": json.dumps({"clause": self.tool_arg}),
                        },
                    }
                ],
            }
            finish = "tool_calls"
        usage = {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}
        if request.get("stream"):
            self._stream(model, message, finish, usage)
            return
        self._json(
            200,
            {
                "id": f"chatcmpl-e2e-{len(self.seen_models)}",
                "object": "chat.completion",
                "created": 1798000000,
                "model": model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": usage,
            },
        )

    def _stream(
        self, model: str, message: dict[str, Any], finish: str, usage: dict[str, int]
    ) -> None:
        base = {
            "id": f"chatcmpl-e2e-{len(self.seen_models)}",
            "object": "chat.completion.chunk",
            "created": 1798000000,
            "model": model,
        }
        chunks: list[dict[str, Any]] = [
            {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}
        ]
        if message.get("tool_calls"):
            tool_call = message["tool_calls"][0]
            chunks.append(
                {
                    **base,
                    "choices": [{"index": 0, "delta": {"tool_calls": [{**tool_call, "index": 0}]}}],
                }
            )
        else:
            text = str(message["content"])
            for part in (text[: len(text) // 2], text[len(text) // 2 :]):
                chunks.append({**base, "choices": [{"index": 0, "delta": {"content": part}}]})
        chunks.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        chunks.append({**base, "choices": [], "usage": usage})
        body = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
        body += b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve(
    answer: str, tool_arg: str, provider_key: str | None = None
) -> tuple[ThreadingHTTPServer, int]:
    """Start the fake provider in a thread; returns the server and its port."""
    FakeOpenAI.answer = answer
    FakeOpenAI.tool_arg = tool_arg
    FakeOpenAI.provider_key = provider_key
    FakeOpenAI.seen_models = []
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), FakeOpenAI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port
