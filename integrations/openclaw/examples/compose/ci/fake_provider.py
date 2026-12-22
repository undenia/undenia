# SPDX-License-Identifier: Apache-2.0
"""OpenAI-compatible streamed chat completions on port 9000, for the CI run of the example.

A user message holding ``DO:read:<path>`` gets a ``read`` tool call first; then
(or otherwise) the answer is "example answer".
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        messages = request.get("messages", [])
        users = json.dumps([m.get("content") for m in messages if m.get("role") == "user"])
        tool_done = any(m.get("role") == "tool" for m in messages)
        if "DO:read:" in users and not tool_done:
            path = users.split("DO:read:", 1)[1].split()[0].strip("\\\"'],")
            call = {"index": 0, "id": "call_1", "type": "function", "function": {"name": "read", "arguments": json.dumps({"path": path})}}
            delta, finish = {"role": "assistant", "tool_calls": [call]}, "tool_calls"
        else:
            delta, finish = {"role": "assistant", "content": "example answer"}, "stop"
        base = {"id": "chatcmpl-example", "object": "chat.completion.chunk", "created": 1798000000, "model": request.get("model", "m")}
        chunks = [
            {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}},
        ]
        body = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()  # noqa: S104 - container network
