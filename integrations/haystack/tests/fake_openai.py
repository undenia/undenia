# SPDX-License-Identifier: Apache-2.0
"""A loopback stand-in for the OpenAI chat completions API: no network, no key.

It asks for the ``lookup`` tool once per conversation when tools are given,
answers with a fixed text otherwise, streams on request, and answers 400 to
the model ``fails``.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

FAKE_KEY = "sk-fake-key-3391"
ANSWER_TEXT = "ANSWER-MARK-7731 the review is on friday"
TOOL_ARG_VALUE = "ARGUMENT-MARK-5128 robert"
ERROR_TEXT = "ERROR-MARK-8806 the model refused robert"
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


def _message(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    answered = any(m["role"] == "tool" for m in body["messages"])
    if body.get("tools") and not answered:
        calls = [
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {
                    "name": tool["function"]["name"],
                    "arguments": json.dumps({"query": TOOL_ARG_VALUE}),
                },
            }
            for i, tool in enumerate(body["tools"])
        ]
        return {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls"
    return {"role": "assistant", "content": ANSWER_TEXT}, "stop"


class Handler(BaseHTTPRequestHandler):
    seen: list[dict[str, Any]] = []  # noqa: RUF012 — shared on purpose, reset by the tests

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        type(self).seen.append(body)
        if body["model"] == "fails":
            self._send(400, json.dumps({"error": {"message": ERROR_TEXT}}).encode())
            return
        message, finish = _message(body)
        base = {"id": "chatcmpl-1", "created": 1_790_000_000, "model": "fake-model-2026"}
        if not body.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            reply = {**base, "object": "chat.completion", "choices": [choice], "usage": USAGE}
            self._send(200, json.dumps(reply).encode())
            return
        chunks: list[dict[str, Any]] = [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": word + " "}}]}
            for word in ANSWER_TEXT.split()
        ]
        chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        chunks.append({"choices": [], "usage": USAGE})
        lines = [
            f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **c})}\n\n"
            for c in chunks
        ]
        self._send(200, ("".join(lines) + "data: [DONE]\n\n").encode(), "text/event-stream")


@contextlib.contextmanager
def serve() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
