# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback (no network, no real key).

Answers ``/v1/chat/completions``, plain and streamed, as Aider expects: the
main model answers with one edit of ``invoice.py``, the weak model with a
commit message, and the model ``always-fails`` gets a 400. Any key other than
``expected_key`` gets a 401: the gateway must have replaced the client's
gateway token by the provider key.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SOURCE = "def total(items):\n    return 0\n"
FIXED = "CANARY-CODE-7101"
COMMIT = "feat: CANARY-COMMIT-7102"
MODEL = "gpt-4.1"
WEAK_MODEL = "gpt-4.1-mini"
FAIL_MODEL = "always-fails"
USAGE = {"prompt_tokens": 21, "completion_tokens": 5, "total_tokens": 26}


def edit(comment: str) -> str:
    """An answer in Aider's search/replace form."""
    return (
        "Done.\n\ninvoice.py\n```python\n<<<<<<< SEARCH\n    return 0\n=======\n"
        f"    return sum(items)  # {comment}\n>>>>>>> REPLACE\n```\n"
    )


class _Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers.get("content-length", "0"))))
        self.server.calls.append(request)
        if self.headers.get("authorization") != f"Bearer {self.server.expected_key}":
            self._json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
            return
        model = str(request.get("model", ""))
        if model == FAIL_MODEL:
            self._json(400, {"error": {"message": "refused", "type": "invalid_request_error"}})
            return
        text = COMMIT if model == WEAK_MODEL else edit(self.server.comment)
        base = {"id": "chatcmpl-fake-1", "created": 1798000000, "model": model}
        if request.get("stream"):
            self._stream(base, text)
            return
        message = {"role": "assistant", "content": text}
        choices = [{"index": 0, "message": message, "finish_reason": "stop"}]
        self._json(200, {**base, "object": "chat.completion", "choices": choices, "usage": USAGE})

    def _stream(self, base: dict[str, Any], text: str) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        half = len(text) // 2
        for delta, finish in (
            ({"role": "assistant", "content": text[:half]}, None),
            ({"content": text[half:]}, None),
            ({}, "stop"),
        ):
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            chunk = {**base, "object": "chat.completion.chunk", "choices": [choice]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Server(ThreadingHTTPServer):
    """``calls`` holds the requests; ``comment`` is in the code the model writes."""

    def __init__(self, port: int, expected_key: str) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.expected_key = expected_key
        self.calls: list[dict[str, Any]] = []
        self.comment = FIXED


def start(port: int, expected_key: str) -> Server:
    """Serve on 127.0.0.1:``port`` in a daemon thread."""
    server = Server(port, expected_key)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
