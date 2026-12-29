# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback (no network, no real key).

Answers ``/v1/chat/completions``, plain and streamed:

* when the request offers tools and holds no tool result yet, it asks for one
  tool call: ``charge_card`` when the conversation contains ``CHARGE``, else
  the first tool offered, with :data:`TOOL_ARGS` as arguments;
* a supervisor (it offers ``delegate_task``) hands the question to its
  sub-agent ``clerk_agent``;
* the model ``always-fails`` gets a 400 (a 429 would make a client back off
  and retry for seconds);
* a structured answer is :data:`OBJECT_ANSWER`;
* otherwise it answers :data:`ANSWER_TEXT`.

When ``expected_key`` is set, any other bearer key gets a 401 (the gateway's
LLM proxy must have replaced the client's gateway token by the provider key).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER_TEXT = "CANARY-ANSWER-8811 alice owes 42 on invoice 77"
OBJECT_ANSWER = '{"owed": 42, "note": "CANARY-OBJECT-8814"}'
TOOL_ARGS = {"customer": "alice", "note": "CANARY-ARGS-8812"}
HANDOFF_ARGS = {"task": "CANARY-TASK-8813 what alice owes", "targetAgents": ["clerk_agent"]}
CALL_ID = "call_fake_1"
CREATED = 1798000000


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
        answer = OBJECT_ANSWER if request.get("response_format") else self.state["answer"]
        if tools and not any(m.get("role") == "tool" for m in messages):
            wanted = "charge_card" if "CHARGE" in json.dumps(messages) else tools[0]
            if "delegate_task" in tools:
                self._tool_call(model, "delegate_task", stream, HANDOFF_ARGS)
                return
            self._tool_call(model, wanted if wanted in tools else tools[0], stream)
            return
        if stream:
            self._stream_answer(model)
            return
        self._json(
            200,
            {
                "id": "chatcmpl-fake-1",
                "object": "chat.completion",
                "created": CREATED,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": answer},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            },
        )

    def _tool_call(
        self, model: str, name: str, stream: bool, given: dict[str, Any] | None = None
    ) -> None:
        args = json.dumps(given or self.state["args"])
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
                    "id": "chatcmpl-fake-tool",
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
        self._sse("chatcmpl-fake-tool", model, deltas, usage)

    def _stream_answer(self, model: str) -> None:
        answer = self.state["answer"]
        deltas: list[dict[str, Any]] = [
            {"index": 0, "delta": {"role": "assistant", "content": answer[:10]}},
            {"index": 0, "delta": {"content": answer[10:]}},
            {"index": 0, "delta": {}, "finish_reason": "stop"},
        ]
        usage = {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14}
        self._sse("chatcmpl-fake-2", model, deltas, usage)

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
