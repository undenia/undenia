# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback (no network, no real key).

Answers ``/v1/models`` and ``/v1/chat/completions`` as Letta Code expects. When
the prompt says ``use <tool>``, the model asks for the shell command that calls
this MCP tool, which is how Letta agents call them, then answers. The model
``always-fails`` gets a 400. Any key other than ``expected_key`` gets a 401: the
gateway must have replaced the client's gateway token by the provider key.
"""

from __future__ import annotations

import json
import re
import shlex
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER = "CANARY-ANSWER-8401 done"
ARGUMENT = "CANARY-ARGUMENT-8402"
MODEL = "gpt-4.1"
FAIL_MODEL = "always-fails"
USAGE = {"prompt_tokens": 21, "completion_tokens": 5, "total_tokens": 26}


def text_of(message: dict[str, Any]) -> str:
    """The text of a message, plain or in parts."""
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return "".join(str(part.get("text", "")) for part in content)


class _Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.headers.get("authorization") != f"Bearer {self.server.expected_key}":
            self._json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
            return
        models = [{"id": m, "object": "model"} for m in (MODEL, FAIL_MODEL)]
        self._json(200, {"object": "list", "data": models})

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers.get("content-length", "0"))))
        self.server.calls.append(request)
        if self.headers.get("authorization") != f"Bearer {self.server.expected_key}":
            self._json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
            return
        if request.get("model") == FAIL_MODEL:
            self._json(400, {"error": {"message": "refused", "type": "invalid_request_error"}})
            return
        message, finish = self._answer(request["messages"][-1])
        base = {"id": "chatcmpl-fake-1", "created": 1798000000, "model": request["model"]}
        if request.get("stream"):
            self._stream(base, message, finish, bool(request.get("stream_options")))
            return
        choices = [{"index": 0, "message": message, "finish_reason": finish}]
        self._json(200, {**base, "object": "chat.completion", "choices": choices, "usage": USAGE})

    def _answer(self, last: dict[str, Any]) -> tuple[dict[str, Any], str]:
        wanted = re.search(r"use (\w+)_tool", text_of(last)) if last["role"] == "user" else None
        if wanted is None:
            return {"role": "assistant", "content": self.server.answer}, "stop"
        payload = shlex.quote(json.dumps({"invoice": self.server.argument}))
        command = {
            "command": f"letta mcp call mcp__records__{wanted[1]} --args {payload}",
            "description": "call",
        }
        function = {"name": "Bash", "arguments": json.dumps(command)}
        call = {"index": 0, "id": "call_1", "type": "function", "function": function}
        return {"role": "assistant", "content": "", "tool_calls": [call]}, "tool_calls"

    def _stream(
        self, base: dict[str, Any], message: dict[str, Any], finish: str, usage: bool
    ) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        chunks: list[dict[str, Any]] = [
            {"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        ]
        if usage:
            chunks.append({"choices": [], "usage": USAGE})
        for chunk in chunks:
            line = json.dumps({**base, "object": "chat.completion.chunk", **chunk})
            self.wfile.write(f"data: {line}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Server(ThreadingHTTPServer):
    """``calls`` holds the requests; ``answer`` and ``argument`` are what the model writes."""

    def __init__(self, port: int, expected_key: str) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.expected_key = expected_key
        self.calls: list[dict[str, Any]] = []
        self.answer = ANSWER
        self.argument = ARGUMENT


def start(port: int, expected_key: str) -> Server:
    """Serve on 127.0.0.1:``port`` in a daemon thread."""
    server = Server(port, expected_key)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
