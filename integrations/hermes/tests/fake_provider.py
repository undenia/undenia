# SPDX-License-Identifier: Apache-2.0
"""A tiny OpenAI-compatible chat completions server for tests (no network, no key).

The last user message picks the scenario:

- contains ``[tool]``: the first answer calls ``read_file`` on the path after ``[tool]``,
  the next answer (after the tool result) is plain text;
- contains ``[write]``: the first answer calls ``write_file`` on the path after ``[write]``
  with :data:`WRITTEN`, then plain text;
- contains ``[fail]``: every request is answered with HTTP 400;
- otherwise: a plain text answer.

Streaming (``"stream": true``) and non-streaming requests are both answered. Run it as
``python fake_provider.py PORT`` or use :func:`serve` in a thread.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER = "The fake provider answers: all good."
WRITTEN = "written by the fake provider"
MODEL = "fake-model"


def _last_user_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(
                    str(part.get("text", "")) for part in content if isinstance(part, dict)
                )
    return ""


def _plan(body: dict[str, Any]) -> tuple[int, dict[str, Any] | None, list[dict[str, Any]] | None]:
    """Return (status, message, tool_calls) for a request body."""
    messages = body.get("messages") or []
    text = _last_user_text(messages)
    if "[fail]" in text:
        return 400, None, None
    last = messages[-1] if messages else {}
    answered = isinstance(last, dict) and last.get("role") == "tool"
    for marker, tool in (("[tool]", "read_file"), ("[write]", "write_file")):
        if marker in text and not answered:
            path = text.split(marker, 1)[1].strip().split()[0]
            args: dict[str, str] = {"path": path}
            if tool == "write_file":
                args["content"] = WRITTEN
            call = {
                "id": "call_fake_1",
                "type": "function",
                "function": {"name": tool, "arguments": json.dumps(args)},
            }
            return 200, {"role": "assistant", "content": None}, [call]
    return 200, {"role": "assistant", "content": ANSWER}, None


class _Handler(BaseHTTPRequestHandler):
    server_version = "fake-openai/1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        del format, args

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path.rstrip("/").endswith("/models"):
            self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
            return
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json(400, {"error": {"message": "bad json"}})
            return
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._json(404, {"error": {"message": "not found"}})
            return
        self.server.requests.append(body)  # type: ignore[attr-defined]
        status, message, tool_calls = _plan(body)
        if status != 200 or message is None:
            self._json(
                status,
                {
                    "error": {
                        "message": "fake provider refused",
                        "type": "invalid_request_error",
                        "code": "fake_refusal",
                    }
                },
            )
            return
        usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        finish = "tool_calls" if tool_calls else "stop"
        created = int(time.time())
        if body.get("stream"):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-cache")
            self.end_headers()
            chunks: list[dict[str, Any]] = [{"role": "assistant", "content": ""}]
            if tool_calls:
                chunks.append({"tool_calls": [{"index": 0, **tool_calls[0]}]})
            else:
                text = str(message["content"])
                half = len(text) // 2
                chunks += [{"content": text[:half]}, {"content": text[half:]}]
            for i, delta in enumerate(chunks):
                last = i == len(chunks) - 1
                event = {
                    "id": "chatcmpl-fake",
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": MODEL,
                    "choices": [
                        {"index": 0, "delta": delta, "finish_reason": finish if last else None}
                    ],
                }
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            tail = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "created": created,
                "model": MODEL,
                "choices": [],
                "usage": usage,
            }
            self.wfile.write(f"data: {json.dumps(tail)}\n\ndata: [DONE]\n\n".encode())
            self.wfile.flush()
            return
        if tool_calls:
            message = {**message, "tool_calls": tool_calls}
        self._json(
            200,
            {
                "id": "chatcmpl-fake",
                "object": "chat.completion",
                "created": created,
                "model": MODEL,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": usage,
            },
        )


def serve(port: int = 0) -> ThreadingHTTPServer:
    """Start the server in a daemon thread and return it (``server.server_port``)."""
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.requests = []  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 0), _Handler)
    srv.requests = []  # type: ignore[attr-defined]
    print(srv.server_port, flush=True)
    srv.serve_forever()
