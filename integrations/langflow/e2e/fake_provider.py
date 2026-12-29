# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback (no network, no real key).

Answers ``/v1/chat/completions``, plain and streamed:

* when the request offers tools and holds no tool result yet, it asks for one
  tool call, chosen by a mark in the conversation: ``VOID`` picks
  ``void_invoice`` (fails on the MCP server), ``CALC`` the tool whose name
  holds ``calc`` or ``evaluate`` (Langflow's built-in calculator, with
  :data:`CALC_ARGS`), otherwise ``lookup_invoice`` or the first tool offered,
  with :data:`TOOL_ARGS` as arguments;
* the model ``always-fails`` gets a 400 (a 429 would make the OpenAI client
  back off and retry for seconds);
* otherwise it answers :data:`ANSWER_TEXT`.

When ``expected_key`` is set, any other bearer key gets a 401 (the gateway's
LLM proxy must have replaced the client's gateway token by the provider key).
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER_TEXT = "CANARY-ANSWER-8811 alice owes 42 on invoice 77"
TOOL_ARGS = {"invoice": "CANARY-ARGS-8812"}
CALC_ARGS = {"expression": "6 * 7"}
CALL_ID = "call_langflow_1"
CREATED = 1798000000


def _pick(tools: list[str], conversation: str) -> str:
    """The tool the fake model asks for."""
    if "VOID" in conversation and "void_invoice" in tools:
        return "void_invoice"
    if "CALC" in conversation:
        for t in tools:
            if "calc" in t or "evaluate" in t:
                return t
    return "lookup_invoice" if "lookup_invoice" in tools else tools[0]


class _Handler(BaseHTTPRequestHandler):
    expected_key = ""
    calls: list[dict[str, Any]]
    # Answer and tool arguments (the property test changes them per example).
    state: dict[str, Any]

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        self.calls.append(request)
        if self.expected_key and self.headers.get("authorization") != f"Bearer {self.expected_key}":
            self._json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
            return
        model = str(request.get("model", "m"))
        if model == "always-fails":
            self._json(
                400, {"error": {"message": "model refused", "type": "invalid_request_error"}}
            )
            return
        messages = request.get("messages", [])
        tools = [t["function"]["name"] for t in request.get("tools") or []]
        stream = bool(request.get("stream"))
        if tools and not any(m.get("role") == "tool" for m in messages):
            self._tool_call(model, _pick(tools, json.dumps(messages)), stream)
            return
        if stream:
            self._stream_answer(model)
            return
        self._json(
            200,
            {
                "id": "chatcmpl-langflow-1",
                "object": "chat.completion",
                "created": CREATED,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": self.state["answer"]},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            },
        )

    def _tool_call(self, model: str, name: str, stream: bool) -> None:
        calc = "calc" in name or "evaluate" in name
        args = json.dumps(CALC_ARGS if calc else self.state["args"])
        usage = {"prompt_tokens": 15, "completion_tokens": 6, "total_tokens": 21}
        if not stream:
            call = {
                "id": CALL_ID,
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
            self._json(
                200,
                {
                    "id": "chatcmpl-langflow-tool",
                    "object": "chat.completion",
                    "created": CREATED,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": None, "tool_calls": [call]},
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": usage,
                },
            )
            return
        function = {"name": name, "arguments": ""}
        head = {"index": 0, "id": CALL_ID, "type": "function", "function": function}
        deltas: list[dict[str, Any]] = [
            {"index": 0, "delta": {"role": "assistant", "content": None, "tool_calls": [head]}},
            {
                "index": 0,
                "delta": {"tool_calls": [{"index": 0, "function": {"arguments": args[:10]}}]},
            },
            {
                "index": 0,
                "delta": {"tool_calls": [{"index": 0, "function": {"arguments": args[10:]}}]},
            },
            {"index": 0, "delta": {}, "finish_reason": "tool_calls"},
        ]
        self._sse("chatcmpl-langflow-tool", model, deltas, usage)

    def _stream_answer(self, model: str) -> None:
        answer = self.state["answer"]
        deltas: list[dict[str, Any]] = [
            {"index": 0, "delta": {"role": "assistant", "content": answer[:10]}},
            {"index": 0, "delta": {"content": answer[10:]}},
            {"index": 0, "delta": {}, "finish_reason": "stop"},
        ]
        usage = {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14}
        self._sse("chatcmpl-langflow-2", model, deltas, usage)

    def _sse(
        self, rid: str, model: str, deltas: list[dict[str, Any]], usage: dict[str, int]
    ) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        base = {"id": rid, "object": "chat.completion.chunk", "created": CREATED, "model": model}
        for c in deltas:
            self.wfile.write(f"data: {json.dumps({**base, 'choices': [c]})}\n\n".encode())
        last = {**base, "choices": [], "usage": usage}
        self.wfile.write(f"data: {json.dumps(last)}\n\ndata: [DONE]\n\n".encode())
        self.wfile.flush()

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Server(ThreadingHTTPServer):
    """The provider: ``calls`` holds the requests, ``state`` the answer and tool arguments."""

    calls: list[dict[str, Any]]
    state: dict[str, Any]


def start(port: int, expected_key: str = "") -> Server:
    """Serve on 127.0.0.1:``port`` in a daemon thread."""
    calls: list[dict[str, Any]] = []
    state: dict[str, Any] = {"answer": ANSWER_TEXT, "args": TOOL_ARGS}
    handler = type(
        "Handler", (_Handler,), {"expected_key": expected_key, "calls": calls, "state": state}
    )
    server = Server(("127.0.0.1", port), handler)
    server.calls, server.state = calls, state
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wait_port(port: int, timeout: float = 30.0) -> None:
    """Wait until something listens on 127.0.0.1:``port`` (the fake MCP server)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError(f"nothing listens on port {port}")
