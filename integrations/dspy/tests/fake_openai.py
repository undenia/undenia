# SPDX-License-Identifier: Apache-2.0
"""A loopback stand-in for the OpenAI chat completions API: no network, no key.

It asks for the tools once per conversation when there are some, answers with a
fixed text otherwise, streams on request, and answers 400 to the model
``fails``.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

FAKE_KEY = "sk-fake-key-3391"
ANSWER_TEXT = "ANSWER-MARK-7731 the review is on friday"
TOOL_ARG_VALUE = "ARGUMENT-MARK-5128 robert"
ERROR_TEXT = "ERROR-MARK-8806 the model refused robert"
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


def _message(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """What a model would answer to DSPy's adapters, or a plain text."""
    asked = str(body["messages"][-1]["content"])
    said = str(body["messages"])
    answered = "RESULT-MARK" in said or "9:00 to 17:00" in said
    names = [t["function"]["name"] for t in body.get("tools") or []]
    if names:  # native tool calls (DSPy 3.5)
        picked = ["submit"] if answered else [n for n in names if n != "submit"]
        calls = [
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(
                        {"answer": ANSWER_TEXT} if name == "submit" else {"query": TOOL_ARG_VALUE}
                    ),
                },
            }
            for i, name in enumerate(picked)
        ]
        return {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls"
    if "[[ ## next_tool_name ## ]]" in asked:  # tools described in the prompt
        name = "finish" if answered else "opening_hours" if "opening_hours" in said else "lookup"
        given = {} if answered else {"query": TOOL_ARG_VALUE}
        text = (
            f"[[ ## next_thought ## ]]\n{ANSWER_TEXT}\n\n[[ ## next_tool_name ## ]]\n{name}\n\n"
            f"[[ ## next_tool_args ## ]]\n{json.dumps(given)}\n\n[[ ## completed ## ]]"
        )
    elif "[[ ##" in asked:
        wanted = re.findall(r"\[\[ ## (\w+) ## \]\]", asked.rsplit("Respond", 1)[-1])
        text = "\n\n".join(f"[[ ## {name} ## ]]\n{ANSWER_TEXT}" for name in wanted)
    elif "Output format" in asked:  # the XML tags of DSPy 3.5
        wanted = re.findall(r"<(\w+)>\n\{", asked.rsplit("Output format", 1)[-1])
        text = "\n".join(f"<{name}>\n{ANSWER_TEXT}\n</{name}>" for name in wanted)
    else:
        text = ANSWER_TEXT
    return {"role": "assistant", "content": text}, "stop"


class Handler(BaseHTTPRequestHandler):
    seen: list[dict[str, Any]] = []  # noqa: RUF012 — shared on purpose, reset by the tests

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        type(self).seen.append(body)
        if body["model"] == "fails":
            self._send(400, json.dumps({"error": {"message": ERROR_TEXT}}).encode())
            return
        message, finish = _message(body)
        base = {"id": "chatcmpl-1", "created": 1_790_000_000, "model": "fake-model-2026"}
        if not body.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            reply = {**base, "object": "chat.completion", "choices": [choice], "usage": USAGE}
            self._send(200, json.dumps(reply).encode())
            return
        chunks: list[dict[str, Any]] = [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": word + " "}}]}
            for word in ANSWER_TEXT.split()
        ]
        chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        chunks.append({"choices": [], "usage": USAGE})
        lines = [
            f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **c})}\n\n"
            for c in chunks
        ]
        self._send(200, ("".join(lines) + "data: [DONE]\n\n").encode(), "text/event-stream")


@contextlib.contextmanager
def serve() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
