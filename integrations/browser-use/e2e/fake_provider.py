# SPDX-License-Identifier: Apache-2.0
"""A fake OpenAI-compatible provider and the web page the agent visits, on loopback.

``GET`` answers the page. ``POST /v1/chat/completions`` plays the model:

* the browser agent asks for one ``python`` cell that opens the page and prints
  its title, then for ``finish``;
* a task that holds ``CHARGE`` asks for the custom tool ``charge_card``, which
  fails, then for ``finish``;
* the judge that browser-use runs after a task gets a verdict;
* the model ``always-fails`` gets a 400.

Any key other than ``expected_key`` gets a 401.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PAGE = "CANARY-PAGE-8901 unpaid"
FINAL = "CANARY-FINAL-8902 alice has not paid"
NOTE = "CANARY-NOTE-8903"
FAIL_MODEL = "always-fails"
USAGE = {"prompt_tokens": 21, "completion_tokens": 5, "total_tokens": 26}


class _Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        self._send(200, "text/html; charset=utf-8", f"<title>{self.server.page}</title>".encode())

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers.get("content-length", "0"))))
        self.server.calls.append(request)
        if self.headers.get("authorization") != f"Bearer {self.server.expected_key}":
            self._json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
            return
        if request.get("model") == FAIL_MODEL:
            self._json(400, {"error": {"message": "refused", "type": "invalid_request_error"}})
            return
        name, arguments = self._call(request)
        function = {"name": name, "arguments": json.dumps(arguments)}
        call = {"index": 0, "id": f"call_{len(self.server.calls)}", "type": "function"}
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{**call, "function": function}],
        }
        base = {"id": "chatcmpl-fake-1", "created": 1798000000, "model": request["model"]}
        if request.get("stream"):
            self._stream(base, message)
            return
        choices = [{"index": 0, "message": message, "finish_reason": "tool_calls"}]
        self._json(200, {**base, "object": "chat.completion", "choices": choices, "usage": USAGE})

    def _call(self, request: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        messages = request["messages"]
        tools = [tool["function"] for tool in request.get("tools", [])]
        if tools and tools[0]["name"] == "final_result":  # the judge
            fields = tools[0]["parameters"].get("properties", {})
            return "final_result", {k: _value(k, spec) for k, spec in fields.items()}
        if any(message["role"] == "tool" for message in messages):
            return "finish", {"result": self.server.final, "success": True}
        if "CHARGE" in str(messages):
            return "charge_card", {"note": NOTE}
        url = f"http://127.0.0.1:{self.server.server_address[1]}/invoice"
        return "python", {"code": f"new_tab({url!r})\nwait_for_load()\nprint(page_info())"}

    def _stream(self, base: dict[str, Any], message: dict[str, Any]) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for part in (
            {"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": USAGE},
        ):
            line = json.dumps({**base, "object": "chat.completion.chunk", **part})
            self.wfile.write(f"data: {line}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def _json(self, status: int, body: dict[str, Any]) -> None:
        self._send(status, "application/json", json.dumps(body).encode())

    def _send(self, status: int, kind: str, raw: bytes) -> None:
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _value(name: str, spec: dict[str, Any]) -> Any:
    """A value of the type the judge's schema asks for."""
    if spec.get("type") == "boolean":
        return name in ("success", "verdict")
    return {"array": [], "string": "fine", "integer": 0, "number": 0}.get(str(spec.get("type")))


class Server(ThreadingHTTPServer):
    """``calls`` holds the requests; ``page`` and ``final`` are what the agent reads and says."""

    def __init__(self, port: int, expected_key: str) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.expected_key = expected_key
        self.calls: list[dict[str, Any]] = []
        self.page = PAGE
        self.final = FINAL


def start(port: int, expected_key: str) -> Server:
    """Serve on 127.0.0.1:``port`` in a daemon thread."""
    server = Server(port, expected_key)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
