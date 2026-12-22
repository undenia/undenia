# SPDX-License-Identifier: Apache-2.0
"""A small OpenAI-compatible provider for tests: Responses and Chat Completions.

It answers like a model that uses tools: when the request offers a handoff
tool (``transfer_to_*``) it calls it once; otherwise, when it offers function
tools and no tool output is in the input yet, it calls the first one with
:data:`TOOL_ARGS`; otherwise it answers :data:`ANSWER_TEXT`. Streaming
(SSE) is supported for both APIs. The model ``fail-model`` gets HTTP 400.

Used by the integration tests and by ``e2e/run.py``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER_TEXT = "ANSWER-MARK-5521 the forecast is sunny"
TOOL_ARG_VALUE = "ARG-MARK-9034 street of bob"
TOOL_ARGS = {"query": TOOL_ARG_VALUE}
FAIL_MODEL = "fail-model"
CREATED = 1798000000


def _usage_responses() -> dict[str, Any]:
    return {
        "input_tokens": 11,
        "output_tokens": 3,
        "total_tokens": 14,
        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    }


def _tool_names(request: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for tool in request.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        name = tool.get("name") or (tool.get("function") or {}).get("name")
        if isinstance(name, str):
            names.append(name)
    return names


def _decide(request: dict[str, Any], tool_outputs: list[str]) -> tuple[str, str] | None:
    """The tool to call as ``(name, arguments json)``, or None to answer."""
    names = _tool_names(request)
    handoffs = [n for n in names if n.startswith("transfer_to_")]
    if handoffs and not tool_outputs:
        return handoffs[0], "{}"
    functions = [n for n in names if not n.startswith("transfer_to_")]
    if functions and not any(o == "function" for o in tool_outputs):
        return functions[0], json.dumps(TOOL_ARGS)
    return None


class FakeOpenAIHandler(BaseHTTPRequestHandler):
    counter = 0
    lock = threading.Lock()
    expected_key: str | None = None
    seen_models: list[str] = []  # noqa: RUF012 - shared on purpose

    def log_message(self, *args: Any) -> None:
        return

    def _next_id(self) -> int:
        with FakeOpenAIHandler.lock:
            FakeOpenAIHandler.counter += 1
            return FakeOpenAIHandler.counter

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        model = str(request.get("model", "m"))
        FakeOpenAIHandler.seen_models.append(model)
        key = FakeOpenAIHandler.expected_key
        if key is not None and self.headers.get("authorization") != f"Bearer {key}":
            self._json(401, {"error": {"message": "bad key", "type": "auth"}})
            return
        if model == FAIL_MODEL:
            self._json(400, {"error": {"message": "bad request", "type": "invalid_request"}})
            return
        if self.path.endswith("/responses"):
            self._responses(request, model)
        elif self.path.endswith("/chat/completions"):
            self._chat(request, model)
        else:
            self._json(404, {"error": {"message": "not found"}})

    # -- Responses API ---------------------------------------------------------

    def _responses(self, request: dict[str, Any], model: str) -> None:
        items = request.get("input")
        outputs: list[str] = []
        if isinstance(items, list):
            calls = {
                i.get("call_id"): i.get("name")
                for i in items
                if isinstance(i, dict) and i.get("type") == "function_call"
            }
            for i in items:
                if isinstance(i, dict) and i.get("type") == "function_call_output":
                    name = str(calls.get(i.get("call_id"), ""))
                    outputs.append("handoff" if name.startswith("transfer_to_") else "function")
        n = self._next_id()
        decision = _decide(request, outputs)
        if decision is None:
            item: dict[str, Any] = {
                "type": "message",
                "id": f"msg_{n}",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": ANSWER_TEXT, "annotations": []}],
            }
        else:
            item = {
                "type": "function_call",
                "id": f"fc_{n}",
                "call_id": f"call_{n}",
                "name": decision[0],
                "arguments": decision[1],
                "status": "completed",
            }
        response = {
            "id": f"resp_{n}",
            "object": "response",
            "created_at": CREATED,
            "model": model,
            "status": "completed",
            "output": [item],
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "usage": _usage_responses(),
        }
        if not request.get("stream"):
            self._json(200, response)
            return
        started = {**response, "status": "in_progress", "output": [], "usage": None}
        events: list[tuple[str, dict[str, Any]]] = [
            ("response.created", {"response": started}),
            ("response.in_progress", {"response": started}),
            ("response.output_item.added", {"output_index": 0, "item": item}),
        ]
        if item["type"] == "message":
            events.append(
                (
                    "response.output_text.delta",
                    {
                        "item_id": item["id"],
                        "output_index": 0,
                        "content_index": 0,
                        "delta": ANSWER_TEXT,
                        "logprobs": [],
                    },
                )
            )
        events += [
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": response}),
        ]
        chunks = []
        for seq, (name, body) in enumerate(events):
            payload = {"type": name, "sequence_number": seq, **body}
            chunks.append(f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode())
        self._sse(chunks)

    # -- Chat Completions --------------------------------------------------------

    def _chat(self, request: dict[str, Any], model: str) -> None:
        messages = request.get("messages") or []
        names = {}
        for m in messages:
            for call in m.get("tool_calls") or []:
                names[call.get("id")] = (call.get("function") or {}).get("name", "")
        outputs = [
            "handoff"
            if str(names.get(m.get("tool_call_id"), "")).startswith("transfer_to_")
            else "function"
            for m in messages
            if m.get("role") == "tool"
        ]
        n = self._next_id()
        decision = _decide(request, outputs)
        message: dict[str, Any] = {"role": "assistant", "content": None}
        finish = "tool_calls"
        if decision is None:
            message["content"] = ANSWER_TEXT
            finish = "stop"
        else:
            message["tool_calls"] = [
                {
                    "id": f"call_{n}",
                    "type": "function",
                    "function": {"name": decision[0], "arguments": decision[1]},
                }
            ]
        usage = {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}
        if not request.get("stream"):
            self._json(
                200,
                {
                    "id": f"chatcmpl-{n}",
                    "object": "chat.completion",
                    "created": CREATED,
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                },
            )
            return
        base = {"id": f"chatcmpl-{n}", "object": "chat.completion.chunk", "created": CREATED}
        delta: dict[str, Any] = {"role": "assistant"}
        if decision is None:
            delta["content"] = ANSWER_TEXT
        else:
            delta["tool_calls"] = [{"index": 0, **message["tool_calls"][0]}]
        bodies = [
            {**base, "model": model, "choices": [{"index": 0, "delta": delta}]},
            {
                **base,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
            },
            {**base, "model": model, "choices": [], "usage": usage},
        ]
        chunks = [f"data: {json.dumps(b)}\n\n".encode() for b in bodies]
        chunks.append(b"data: [DONE]\n\n")
        self._sse(chunks)

    # -- plumbing -------------------------------------------------------------------

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _sse(self, chunks: list[bytes]) -> None:
        raw = b"".join(chunks)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@contextmanager
def serve(port: int = 0, expected_key: str | None = None) -> Iterator[str]:
    """Run the fake provider on loopback; yields its base URL (``.../v1``)."""
    FakeOpenAIHandler.expected_key = expected_key
    server = ThreadingHTTPServer(("127.0.0.1", port), FakeOpenAIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
