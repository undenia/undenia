# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback (no network, no real key).

Answers ``/v1/chat/completions``, plain and streamed:

* when the request offers tools and holds no tool result yet, it asks for one
  tool call: ``charge_card`` when the prompt contains ``CHARGE``, else the
  first tool offered, with :data:`TOOL_ARGS` as arguments;
* the model ``always-fails`` gets a 429, like a rate-limited provider;
* otherwise it answers :data:`ANSWER_TEXT`.

When ``expected_key`` is set, any other bearer key gets a 401 (the gateway's
LLM proxy must have replaced the client's gateway token by the provider key).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER_TEXT = "ANSWER-MARK-7711 alice owes 42 on invoice 77"
TOOL_ARGS = {"customer": "alice", "note": "ARGS-MARK-7712"}
CALL_ID = "call_pyd_1"


class _Handler(BaseHTTPRequestHandler):
    expected_key = ""

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        if self.expected_key and self.headers.get("authorization") != f"Bearer {self.expected_key}":
            self._json(401, {"error": {"message": "bad key"}})
            return
        model = str(request.get("model", "m"))
        if model == "always-fails":
            self._json(429, {"error": {"message": "rate limited", "type": "rate_limit"}})
            return
        messages = request.get("messages", [])
        tools = [t["function"]["name"] for t in request.get("tools") or []]
        if tools and not any(m.get("role") == "tool" for m in messages):
            wanted = "charge_card" if "CHARGE" in json.dumps(messages) else tools[0]
            self._tool_call(model, wanted if wanted in tools else tools[0])
            return
        if request.get("stream"):
            self._stream(model)
            return
        self._json(
            200,
            {
                "id": "chatcmpl-pyd-1",
                "object": "chat.completion",
                "created": 1798000000,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": ANSWER_TEXT},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            },
        )

    def _tool_call(self, model: str, name: str) -> None:
        call = {
            "id": CALL_ID,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(TOOL_ARGS)},
        }
        self._json(
            200,
            {
                "id": "chatcmpl-pyd-tool",
                "object": "chat.completion",
                "created": 1798000000,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": None, "tool_calls": [call]},
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 15, "completion_tokens": 6, "total_tokens": 21},
            },
        )

    def _stream(self, model: str) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        base = {"id": "chatcmpl-pyd-2", "object": "chat.completion.chunk", "created": 1798000000}
        chunks = [
            {"index": 0, "delta": {"role": "assistant", "content": ANSWER_TEXT[:10]}},
            {"index": 0, "delta": {"content": ANSWER_TEXT[10:]}},
            {"index": 0, "delta": {}, "finish_reason": "stop"},
        ]
        for c in chunks:
            event = {**base, "model": model, "choices": [c]}
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
        usage = {
            **base,
            "model": model,
            "choices": [],
            "usage": {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14},
        }
        self.wfile.write(f"data: {json.dumps(usage)}\n\ndata: [DONE]\n\n".encode())
        self.wfile.flush()

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def start(port: int, expected_key: str = "") -> ThreadingHTTPServer:
    """Serve on 127.0.0.1:``port`` in a daemon thread."""
    handler = type("Handler", (_Handler,), {"expected_key": expected_key})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
