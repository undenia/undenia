# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback, for the fixture captures.

No network and no real key. It answers what agent frameworks call:

- ``POST /v1/chat/completions``, plain and streamed (Strands always streams);
- ``POST /v1/responses``, plain and streamed (OpenAI Agents SDK default);
- ``POST /v1/embeddings``.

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
CREATED = 1798000000


def _has_tool_result(request: dict[str, Any]) -> bool:
    for m in request.get("messages", []) or []:
        if isinstance(m, dict) and m.get("role") == "tool":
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
        tools = request.get("tools") or []
        call = None
        if tools and not _has_tool_result(request):
            call = (f"call_fake_{n}", _tool_name(tools[0]), json.dumps({"query": TOOL_ARG}))
        if self.path.endswith("/responses"):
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
