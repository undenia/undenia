# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback, for the fixture captures.

No network and no real key. It answers what agent frameworks call:

- ``POST /v1/chat/completions``, plain and streamed (Strands always streams);
- ``POST /v1/responses``, plain and streamed (OpenAI Agents SDK default);
- ``POST /v1/embeddings``;
- ``POST /v1/messages``, plain and streamed (Anthropic Messages API).

A request for the model ``FAIL_MODEL`` gets an HTTP 400 error in the
provider's format (a failed model call).

The first request of a conversation that offers tools gets one tool call
(the first tool, arguments ``{"query": <canary>}``); once a tool result is
in the conversation the answer is text. Every piece of content it returns
is a canary (``fake_provider.CANARY_RE``), so the scrubber can prove that
no answer, argument or result survives in a fixture.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER = "CANARY-ANSWER-5521 the invoice total is 42"
TOOL_ARG = "CANARY-TOOLARG-5522"
FAIL_MODEL = "gpt-e2e-fail"
ERROR_MESSAGE = "CANARY-ERROR-5523 model refused"
CREATED = 1798000000


def _has_tool_result(request: dict[str, Any]) -> bool:
    for m in request.get("messages", []) or []:
        if isinstance(m, dict) and m.get("role") == "tool":
            return True
        # Anthropic: a user message holding a `tool_result` block.
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            return True
    items = request.get("input")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("type") == "function_call_output":
                return True
    return False


def _tool_name(tool: dict[str, Any]) -> str:
    fn = tool.get("function")
    if isinstance(fn, dict):
        return str(fn.get("name", "tool"))
    return str(tool.get("name", "tool"))


def _usage(prompt: int, completion: int) -> dict[str, int]:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    counter = 0
    lock = threading.Lock()

    def log_message(self, *args: Any) -> None:
        return

    def _next(self) -> int:
        with self.lock:
            type(self).counter += 1
            return type(self).counter

    def do_GET(self) -> None:
        self._json(200, {"object": "list", "data": [{"id": "gpt-e2e", "object": "model"}]})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        model = str(request.get("model", "gpt-e2e"))
        n = self._next()
        if self.path.endswith("/embeddings"):
            self._json(
                200,
                {
                    "object": "list",
                    "model": model,
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.25, -0.5]}],
                    "usage": {"prompt_tokens": 4, "total_tokens": 4},
                },
            )
            return
        anthropic = self.path.endswith("/messages")
        if model == FAIL_MODEL:
            error = {"message": ERROR_MESSAGE, "type": "invalid_request_error"}
            if anthropic:
                self._json(400, {"type": "error", "error": error})
            else:
                self._json(400, {"error": {**error, "param": None, "code": None}})
            return
        tools = request.get("tools") or []
        call = None
        if tools and not _has_tool_result(request):
            prefix = "toolu_fake_" if anthropic else "call_fake_"
            call = (f"{prefix}{n}", _tool_name(tools[0]), json.dumps({"query": TOOL_ARG}))
        if anthropic:
            self._messages(model, n, call, bool(request.get("stream")))
        elif self.path.endswith("/responses"):
            self._responses(model, n, call, bool(request.get("stream")))
        else:
            self._chat(model, n, call, bool(request.get("stream")))

    # Chat Completions -------------------------------------------------
    def _chat(self, model: str, n: int, call: tuple[str, str, str] | None, stream: bool) -> None:
        cid = f"chatcmpl-fake-{n}"
        if call:
            message: dict[str, Any] = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call[0],
                        "type": "function",
                        "function": {"name": call[1], "arguments": call[2]},
                    }
                ],
            }
            finish, usage = "tool_calls", _usage(15, 6)
        else:
            message = {"role": "assistant", "content": ANSWER}
            finish, usage = "stop", _usage(11, 3)
        if not stream:
            self._json(
                200,
                {
                    "id": cid,
                    "object": "chat.completion",
                    "created": CREATED,
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                },
            )
            return
        base = {"id": cid, "object": "chat.completion.chunk", "created": CREATED, "model": model}
        if call:
            deltas: list[dict[str, Any]] = [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": call[0],
                            "type": "function",
                            "function": {"name": call[1], "arguments": ""},
                        }
                    ],
                },
                {"tool_calls": [{"index": 0, "function": {"arguments": call[2]}}]},
            ]
        else:
            deltas = [{"role": "assistant", "content": ANSWER[:10]}, {"content": ANSWER[10:]}]
        events = [
            {**base, "choices": [{"index": 0, "delta": d, "finish_reason": None}]} for d in deltas
        ]
        events.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        events.append({**base, "choices": [], "usage": usage})
        self._sse([f"data: {json.dumps(e)}\n\n" for e in events] + ["data: [DONE]\n\n"])

    # Responses ---------------------------------------------------------
    def _responses(
        self, model: str, n: int, call: tuple[str, str, str] | None, stream: bool
    ) -> None:
        rid = f"resp_fake_{n}"
        if call:
            item: dict[str, Any] = {
                "type": "function_call",
                "id": f"fc_fake_{n}",
                "call_id": call[0],
                "name": call[1],
                "arguments": call[2],
                "status": "completed",
            }
            usage: dict[str, Any] = {"input_tokens": 15, "output_tokens": 6, "total_tokens": 21}
        else:
            item = {
                "type": "message",
                "id": f"msg_fake_{n}",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": ANSWER, "annotations": []}],
            }
            usage = {"input_tokens": 11, "output_tokens": 3, "total_tokens": 14}
        usage |= {
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }
        response = {
            "id": rid,
            "object": "response",
            "created_at": CREATED,
            "status": "completed",
            "model": model,
            "output": [item],
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "usage": usage,
        }
        if not stream:
            self._json(200, response)
            return
        start = {**response, "status": "in_progress", "output": [], "usage": None}
        events = [
            (
                "response.created",
                {"type": "response.created", "sequence_number": 0, "response": start},
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "sequence_number": 1,
                    "output_index": 0,
                    "item": item,
                },
            ),
            (
                "response.output_item.done",
                {
                    "type": "response.output_item.done",
                    "sequence_number": 2,
                    "output_index": 0,
                    "item": item,
                },
            ),
            (
                "response.completed",
                {"type": "response.completed", "sequence_number": 3, "response": response},
            ),
        ]
        self._sse([f"event: {name}\ndata: {json.dumps(body)}\n\n" for name, body in events])

    # Anthropic Messages ------------------------------------------------
    def _messages(
        self, model: str, n: int, call: tuple[str, str, str] | None, stream: bool
    ) -> None:
        if call:
            block: dict[str, Any] = {
                "type": "tool_use",
                "id": call[0],
                "name": call[1],
                "input": json.loads(call[2]),
            }
            stop, tin, tout = "tool_use", 15, 6
        else:
            block = {"type": "text", "text": ANSWER}
            stop, tin, tout = "end_turn", 11, 3
        message: dict[str, Any] = {
            "id": f"msg_fake_{n}",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [block],
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": tin, "output_tokens": tout},
        }
        if not stream:
            self._json(200, message)
            return
        start: dict[str, Any] = {
            **message,
            "content": [],
            "stop_reason": None,
            "usage": {"input_tokens": tin, "output_tokens": 1},
        }
        if call:
            first = {**block, "input": {}}
            deltas = [{"type": "input_json_delta", "partial_json": call[2]}]
        else:
            first = {"type": "text", "text": ""}
            deltas = [
                {"type": "text_delta", "text": ANSWER[:10]},
                {"type": "text_delta", "text": ANSWER[10:]},
            ]
        events: list[tuple[str, dict[str, Any]]] = [
            ("message_start", {"type": "message_start", "message": start}),
            (
                "content_block_start",
                {"type": "content_block_start", "index": 0, "content_block": first},
            ),
            *[
                ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": d})
                for d in deltas
            ],
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"output_tokens": tout},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
        self._sse([f"event: {name}\ndata: {json.dumps(body)}\n\n" for name, body in events])

    # Plumbing ----------------------------------------------------------
    def _sse(self, chunks: list[str]) -> None:
        raw = "".join(chunks).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def start(port: int) -> ThreadingHTTPServer:
    """Serve on ``127.0.0.1:port`` in a daemon thread."""
    handler = type("Handler", (_Handler,), {"counter": 0, "lock": threading.Lock()})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
