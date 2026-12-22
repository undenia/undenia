# SPDX-License-Identifier: Apache-2.0
"""A tiny OpenAI-compatible provider for tests and the end-to-end script.

Behaviour, so that a real CrewAI crew can run without any network or key:

* model ``gpt-fail``: HTTP 400 (the OpenAI client does not retry it);
* when the request offers tools and no tool result is in the conversation
  yet, the first answer is a call of the first tool, with ``TOOL_ARGS``;
* when the prompt asks for the ReAct text format (no native tools), the
  first answer is an ``Action:`` block for the first tool named in it;
* otherwise the answer is ``ANSWER_TEXT``, as JSON or as a server-sent
  event stream when ``stream`` is set.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER_TEXT = "ANSWER-MARK-4410 the crew is done"
TOOL_ARG_TEXT = "TOOL-ARG-MARK-2207 count these words"
TOOL_ARGS: dict[str, Any] = {"text": TOOL_ARG_TEXT}
FAIL_MODEL = "gpt-fail"


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request: dict[str, Any] = json.loads(self.rfile.read(length) or b"{}")
        with self.server.lock:
            self.server.requests.append(request)
        model = str(request.get("model", "m"))
        if model.endswith(FAIL_MODEL):
            self._json(400, {"error": {"message": "bad request", "type": "invalid_request"}})
            return
        messages = request.get("messages") or []
        has_tool_result = any(
            isinstance(m, dict) and m.get("role") == "tool" for m in messages
        ) or any(
            isinstance(m, dict)
            and m.get("role") != "system"
            and "Observation:" in str(m.get("content", ""))
            for m in messages
        )
        tools = request.get("tools") or []
        message: dict[str, Any]
        finish = "stop"
        if tools and not has_tool_result:
            name = tools[0].get("function", {}).get("name", "tool")
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_fake_1",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(TOOL_ARGS)},
                    }
                ],
            }
            finish = "tool_calls"
        elif not tools and not has_tool_result and (react := _react_tool(messages)):
            content = (
                "Thought: I should use the tool\n"
                f"Action: {react}\nAction Input: {json.dumps(TOOL_ARGS)}"
            )
            message = {"role": "assistant", "content": content}
        else:
            text = (
                ANSWER_TEXT
                if tools or not _wants_react(messages)
                else (f"Thought: I now know the final answer\nFinal Answer: {ANSWER_TEXT}")
            )
            message = {"role": "assistant", "content": text}
        if request.get("stream"):
            self._stream(model, message, finish)
            return
        self._json(
            200,
            {
                "id": "chatcmpl-fake-1",
                "object": "chat.completion",
                "created": 1798000000,
                "model": model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            },
        )

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _stream(self, model: str, message: dict[str, Any], finish: str) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        base = {
            "id": "chatcmpl-fake-s",
            "object": "chat.completion.chunk",
            "created": 1798000000,
            "model": model,
        }
        deltas: list[dict[str, Any]] = [{"role": "assistant", "content": ""}]
        if message.get("tool_calls"):
            call = message["tool_calls"][0]
            deltas.append({"tool_calls": [{"index": 0, **call}]})
        else:
            words = str(message["content"]).split(" ")
            deltas += [
                {"content": w + (" " if i < len(words) - 1 else "")} for i, w in enumerate(words)
            ]
        for delta in deltas:
            chunk = {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        last = {
            **base,
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
        }
        self.wfile.write(f"data: {json.dumps(last)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def _text(messages: list[Any]) -> str:
    return "\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))


def _wants_react(messages: list[Any]) -> bool:
    return "Action Input:" in _text(messages)


def _react_tool(messages: list[Any]) -> str | None:
    if not _wants_react(messages):
        return None
    found = re.search(r"Tool Name: ([^\n]+)", _text(messages))
    return found.group(1).strip() if found else None


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []


class FakeProvider:
    """A running fake provider: ``base_url`` and the requests it received."""

    def __init__(self, server: _Server) -> None:
        self._server = server
        self.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"

    @property
    def requests(self) -> list[dict[str, Any]]:
        with self._server.lock:
            return list(self._server.requests)


@contextmanager
def fake_provider() -> Iterator[FakeProvider]:
    server = _Server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield FakeProvider(server)
    finally:
        server.shutdown()
        server.server_close()
