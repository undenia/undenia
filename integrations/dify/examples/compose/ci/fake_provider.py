# SPDX-License-Identifier: Apache-2.0
"""OpenAI-compatible chat completions for the CI run of the Dify example.

Plays the agent's turns, decided by the last user message:

- it contains ``FAIL-MODEL``: answers HTTP 500 (a failed model call);
- it contains ``FAIL-TOOL``: asks for the MCP tool ``explode`` (which fails),
  then answers once the tool message is there;
- otherwise, when tools are offered: asks for the MCP tool ``echo``, then
  answers once its result is there;
- no tools (credential validation, titles, the direct app): a short answer.

Each request is noted in ``$STATE_DIR/progress`` (path, tools, stream: never
content). Listens on ``$FAKE_PROVIDER_HOST:$FAKE_PROVIDER_PORT`` (default
127.0.0.1:9000, in the gateway's network namespace).
"""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

STATE = Path(os.environ.get("STATE_DIR", "/state")) / "progress"
HOST = os.environ.get("FAKE_PROVIDER_HOST", "127.0.0.1")
PORT = int(os.environ.get("FAKE_PROVIDER_PORT", "9000"))
KEY = os.environ.get("FAKE_PROVIDER_KEY", "")
# Local end-to-end check only: every request body, for the test fixtures.
CAPTURE = os.environ.get("CAPTURE_FILE", "")
ECHO_TEXT = "DIFY-ARGS-MARK-4471"
ANSWER = "DIFY-ANSWER-MARK-2208 done"


def note(line: str) -> None:
    with STATE.open("a") as f:
        f.write(line + "\n")


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return ""


def last_user(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return text_of(message.get("content"))
    return ""


def tool_names(request: dict[str, Any]) -> list[str]:
    return [str(t.get("function", {}).get("name", "")) for t in request.get("tools") or []]


def plan(request: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """HTTP status and assistant message for a request."""
    messages = request.get("messages") or []
    query = last_user(messages)
    if "FAIL-MODEL" in query:
        return 500, {}
    names = tool_names(request)
    if not names:
        return 200, {"role": "assistant", "content": "example answer"}
    # Tool messages after the last user message: this turn's tool results.
    after_user: list[dict[str, Any]] = []
    for message in reversed(messages):
        if message.get("role") == "user":
            break
        after_user.append(message)
    if any(m.get("role") == "tool" for m in after_user):
        return 200, {"role": "assistant", "content": ANSWER}
    wanted = "explode" if "FAIL-TOOL" in query else "echo"
    tool = next((n for n in names if n == wanted or n.endswith(f"_{wanted}")), None)
    if tool is None:
        note(f"no {wanted} tool among {names}")
        return 200, {"role": "assistant", "content": ANSWER}
    note(f"tool {tool}")
    call = {
        "id": f"call_{wanted}",
        "type": "function",
        "function": {"name": tool, "arguments": json.dumps({"text": ECHO_TEXT})},
    }
    return 200, {"role": "assistant", "content": None, "tool_calls": [call]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write(f"fake provider: {fmt % args}\n")

    def do_GET(self) -> None:
        self._send(200, {"object": "list", "data": [{"id": "gpt-ci", "object": "model"}]})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        stream = bool(request.get("stream"))
        note(f"request {self.path} tools={len(tool_names(request))} stream={stream}")
        if CAPTURE:
            auth = self.headers.get("authorization", "")
            with open(CAPTURE, "a") as f:
                f.write(json.dumps({"path": self.path, "auth": auth, "body": request}) + "\n")
        if KEY and self.headers.get("authorization") != f"Bearer {KEY}":
            note("refused: provider key")
            self._send(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
            return
        status, message = plan(request)
        if status != 200:
            note(f"failed {status}")
            self._send(status, {"error": {"message": "upstream failure", "type": "server_error"}})
            return
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        usage = {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57}
        base = {"id": "chatcmpl-dify-ci", "created": 1798000000, "model": request.get("model", "m")}
        if not stream:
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

    def _send(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    STATE.parent.mkdir(parents=True, exist_ok=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
