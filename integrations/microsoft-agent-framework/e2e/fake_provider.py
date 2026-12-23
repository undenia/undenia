# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider on loopback (no network, no real key).

Answers what Microsoft Agent Framework's OpenAI clients call:

* ``POST /v1/responses`` (``OpenAIChatClient``), plain and streamed;
* ``POST /v1/chat/completions`` (``OpenAIChatCompletionClient``), plain and
  streamed.

When the request offers tools and holds no tool result yet, it asks for one
tool call: ``charge_card`` when the conversation contains ``CHARGE``, else the
first tool offered, with :data:`TOOL_ARGS` as arguments. The model
``always-fails`` gets a 429, like a rate-limited provider. Otherwise it
answers :data:`ANSWER`.

Every piece of content it returns is a canary (``CANARY-<WORD>-<digits>``),
the form the fixture scrubber of ``gateway/tests/otlp/capture/scrub.py``
replaces and checks. When ``expected_key`` is set, any other bearer key gets
a 401 (the gateway's LLM proxy must have swapped the client's gateway token
for the provider key). Modelled on the capture harness's provider
(``gateway/tests/otlp/capture/fake_provider.py``), with failures and tool
selection added.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER = "CANARY-ANSWER-8801 alice owes 42 on invoice 77"
TOOL_ARGS = {"query": "CANARY-TOOLARG-8802 invoice 77"}
CREATED = 1798000000
FAILING_MODEL = "always-fails"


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


def _tool_names(request: dict[str, Any]) -> list[str]:
    names = []
    for tool in request.get("tools") or []:
        fn = tool.get("function")
        names.append(str(fn.get("name") if isinstance(fn, dict) else tool.get("name", "tool")))
    return names


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    expected_key = ""
    answer = ANSWER
    tool_args: dict[str, str] = TOOL_ARGS
    counter = 0
    lock = threading.Lock()
    paths: list[str]

    def log_message(self, *args: Any) -> None:
        return

    def _next(self) -> int:
        with self.lock:
            type(self).counter += 1
            return type(self).counter

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        self.paths.append(self.path)
        if self.expected_key and self.headers.get("authorization") != f"Bearer {self.expected_key}":
            self._json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
            return
        model = str(request.get("model", "gpt-e2e"))
        if model == FAILING_MODEL:
            self._json(429, {"error": {"message": "rate limited", "type": "rate_limit"}})
            return
        n = self._next()
        tools = _tool_names(request)
        call = None
        if tools and not _has_tool_result(request):
            wanted = "charge_card" if "CHARGE" in json.dumps(request) else tools[0]
            name = wanted if wanted in tools else tools[0]
            call = (f"call_maf_{n}", name, json.dumps(self.tool_args))
        stream = bool(request.get("stream"))
        if self.path.endswith("/responses"):
            self._responses(model, n, call, stream)
        else:
            self._chat(model, n, call, stream)

    # Chat Completions -------------------------------------------------
    def _chat(self, model: str, n: int, call: tuple[str, str, str] | None, stream: bool) -> None:
        cid = f"chatcmpl-maf-{n}"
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
            finish, usage = "tool_calls", {"prompt_tokens": 15, "completion_tokens": 6}
        else:
            message = {"role": "assistant", "content": self.answer}
            finish, usage = "stop", {"prompt_tokens": 11, "completion_tokens": 3}
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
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
            text = self.answer
            deltas = [{"role": "assistant", "content": text[:12]}, {"content": text[12:]}]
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
        if call:
            item: dict[str, Any] = {
                "type": "function_call",
                "id": f"fc_maf_{n}",
                "call_id": call[0],
                "name": call[1],
                "arguments": call[2],
                "status": "completed",
            }
            usage: dict[str, Any] = {"input_tokens": 15, "output_tokens": 6, "total_tokens": 21}
        else:
            item = {
                "type": "message",
                "id": f"msg_maf_{n}",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": self.answer, "annotations": []}],
            }
            usage = {"input_tokens": 11, "output_tokens": 3, "total_tokens": 14}
        usage |= {
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }
        response = {
            "id": f"resp_maf_{n}",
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
        events: list[tuple[str, dict[str, Any]]] = [
            ("response.created", {"response": start}),
            ("response.output_item.added", {"output_index": 0, "item": item}),
        ]
        if call:
            events[-1] = (
                "response.output_item.added",
                {"output_index": 0, "item": {**item, "arguments": "", "status": "in_progress"}},
            )
            events += [
                (
                    "response.function_call_arguments.delta",
                    {"output_index": 0, "item_id": item["id"], "delta": call[2]},
                ),
                (
                    "response.function_call_arguments.done",
                    {
                        "output_index": 0,
                        "item_id": item["id"],
                        "arguments": call[2],
                        "name": call[1],
                    },
                ),
            ]
        else:
            text = self.answer
            events += [
                (
                    "response.output_text.delta",
                    {
                        "output_index": 0,
                        "content_index": 0,
                        "item_id": item["id"],
                        "delta": text[:12],
                    },
                ),
                (
                    "response.output_text.delta",
                    {
                        "output_index": 0,
                        "content_index": 0,
                        "item_id": item["id"],
                        "delta": text[12:],
                    },
                ),
            ]
        events += [
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": response}),
        ]
        chunks = []
        for seq, (name, body) in enumerate(events):
            payload = {"type": name, "sequence_number": seq, **body}
            if name == "response.output_text.delta":
                payload["logprobs"] = []
            chunks.append(f"event: {name}\ndata: {json.dumps(payload)}\n\n")
        self._sse(chunks)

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


class FakeProvider(ThreadingHTTPServer):
    """The server, with the request paths it received in :attr:`paths`."""

    paths: list[str]
    handler: type[_Handler]

    def set_content(self, answer: str, tool_args: dict[str, str]) -> None:
        """Answer ``answer`` and ask for tools with ``tool_args`` from now on."""
        self.handler.answer = answer
        self.handler.tool_args = tool_args


def start(port: int, expected_key: str = "") -> FakeProvider:
    """Serve on ``127.0.0.1:port`` in a daemon thread."""
    paths: list[str] = []
    handler = type(
        "Handler",
        (_Handler,),
        {"expected_key": expected_key, "counter": 0, "lock": threading.Lock(), "paths": paths},
    )
    server = FakeProvider(("127.0.0.1", port), handler)
    server.paths = paths
    server.handler = handler
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
