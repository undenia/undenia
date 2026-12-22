# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from undenia.client import Client

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")


class MemoryTransport:
    """Collects the declared events a client sends."""

    def __init__(self) -> None:
        self.lines: list[bytes] = []
        self._lock = threading.Lock()

    def send(self, batch: list[bytes]) -> None:
        with self._lock:
            self.lines.extend(batch)

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [json.loads(line) for line in self.lines]

    @property
    def raw(self) -> bytes:
        with self._lock:
            return b"\n".join(self.lines)


@pytest.fixture
def transport() -> MemoryTransport:
    return MemoryTransport()


@pytest.fixture
def factory(transport: MemoryTransport) -> Iterator[Any]:
    clients: list[Client] = []

    def make(agent_id: str, agent_name: str) -> Client:
        client = Client(
            agent_id=agent_id,
            agent_name=agent_name,
            transport=transport,
            flush_interval=0.01,
        )
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close(timeout=1.0)


def tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class FakeProvider:
    """An OpenAI-compatible provider that plays a script, one entry per request.

    An entry is an assistant message (dict), or an int: answer with that HTTP
    error status. Streaming requests get the same message as server-sent events.
    """

    def __init__(self) -> None:
        self.script: list[dict[str, Any] | int] = []
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self._lock = threading.Lock()
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                request = json.loads(self.rfile.read(length) or b"{}")
                with provider._lock:
                    provider.requests.append(request)
                    provider.headers.append({k.lower(): v for k, v in self.headers.items()})
                    entry = provider.script.pop(0) if provider.script else _final("done")
                if isinstance(entry, int):
                    self._send(entry, {"error": {"message": "scripted failure"}})
                    return
                n = len(provider.requests)
                if request.get("stream"):
                    self._stream(request, entry, n)
                    return
                self._send(
                    200,
                    {
                        "id": f"chatcmpl-fake-{n}",
                        "object": "chat.completion",
                        "created": 1798000000,
                        "model": request.get("model", "m"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": None, **entry},
                                "finish_reason": "tool_calls"
                                if entry.get("tool_calls")
                                else "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57},
                    },
                )

            def _stream(self, request: dict[str, Any], entry: dict[str, Any], n: int) -> None:
                base = {
                    "id": f"chatcmpl-fake-{n}",
                    "object": "chat.completion.chunk",
                    "created": 1798000000,
                    "model": request.get("model", "m"),
                }
                delta: dict[str, Any] = {"role": "assistant"}
                if entry.get("content"):
                    delta["content"] = entry["content"]
                if entry.get("tool_calls"):
                    delta["tool_calls"] = [
                        {**c, "index": i} for i, c in enumerate(entry["tool_calls"])
                    ]
                chunks = [
                    {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                    {
                        **base,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "tool_calls"
                                if entry.get("tool_calls")
                                else "stop",
                            }
                        ],
                    },
                    {
                        **base,
                        "choices": [],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57},
                    },
                ]
                raw = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks)
                raw += b"data: [DONE]\n\n"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def start(self) -> None:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()


def _final(text: str) -> dict[str, Any]:
    return {"tool_calls": [tool_call("call_finish", "finish", {"message": text})]}


@pytest.fixture
def provider() -> Iterator[FakeProvider]:
    fake = FakeProvider()
    fake.start()
    yield fake
    fake.stop()
