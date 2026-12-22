# SPDX-License-Identifier: Apache-2.0
"""OpenAI-compatible chat completions on port 9000, for the CI run of the example.

Plays one agent turn: the first request that offers tools gets a call of the
MCP tool ``echo`` (under whatever name OpenHands gives it, ``echo`` or
``<server>_echo``), the request that carries its result gets a ``finish``
call. Requests without tools (titles...) get a short answer. Writes what it
did to ``$STATE_DIR/progress`` so the CI script knows when the turn is over.
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path(os.environ.get("STATE_DIR", "/state")) / "progress"
PORT = int(os.environ.get("FAKE_PROVIDER_PORT", "9000"))
ECHO_TEXT = "GUI-ARGS-MARK-4471"
ANSWER = "GUI-ANSWER-MARK-2208 done"


def note(line: str) -> None:
    with STATE.open("a") as f:
        f.write(line + "\n")


def tool_names(request: dict) -> list[str]:
    return [t.get("function", {}).get("name", "") for t in request.get("tools") or []]


def answer(request: dict) -> dict:
    names = tool_names(request)
    if not names:
        return {"role": "assistant", "content": "example answer"}
    messages = request.get("messages") or []
    echoed = any(m.get("role") == "tool" and m.get("tool_call_id") == "call_mcp" for m in messages)
    echo = next((n for n in names if n == "echo" or n.endswith("_echo")), None)
    if not echoed and echo is not None:
        note(f"mcp {echo}")
        arguments = json.dumps({"text": ECHO_TEXT})
        call = {
            "id": "call_mcp",
            "type": "function",
            "function": {"name": echo, "arguments": arguments},
        }
        return {"role": "assistant", "content": None, "tool_calls": [call]}
    if echo is None:
        note(f"no echo tool among {names}")
    note("finish")
    arguments = json.dumps({"message": ANSWER})
    call = {
        "id": "call_finish",
        "type": "function",
        "function": {"name": "finish", "arguments": arguments},
    }
    return {"role": "assistant", "content": None, "tool_calls": [call]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write(f"fake provider: {fmt % args}\n")

    def do_GET(self) -> None:
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        stream = bool(request.get("stream"))
        note(f"request {self.path} tools={len(tool_names(request))} stream={stream}")
        message = answer(request)
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        usage = {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57}
        base = {"id": "chatcmpl-example", "created": 1798000000, "model": request.get("model", "m")}
        if not request.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            self._send(
                200, {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
            )
            return
        delta = {k: v for k, v in message.items() if v is not None}
        if "tool_calls" in delta:
            delta["tool_calls"] = [{**c, "index": i} for i, c in enumerate(delta["tool_calls"])]
        chunks = [
            {
                **base,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            },
            {
                **base,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
            },
            {**base, "object": "chat.completion.chunk", "choices": [], "usage": usage},
        ]
        raw = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


STATE.parent.mkdir(parents=True, exist_ok=True)
ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
