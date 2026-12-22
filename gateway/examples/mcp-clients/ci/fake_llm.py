# SPDX-License-Identifier: Apache-2.0
"""A scripted model provider for running real MCP clients headless in CI,
without accounts or API keys.

It speaks just enough of four model APIs for the clients to run one turn:

- OpenAI Chat Completions (``/v1/chat/completions``): OpenCode, Goose;
- OpenAI Responses (``/v1/responses``): Codex CLI;
- Anthropic Messages (``/v1/messages``): Claude Code;
- Gemini (``/v1beta/models/<model>:streamGenerateContent``): Gemini CLI.

Script: when the request offers a tool whose name ends with ``echo`` and the
conversation holds no tool result yet, answer with a call to that tool
(argument ``{"text": <marker>}``); otherwise answer with the text ``DONE``.
Every request is appended to a JSON Lines log for debugging.

    python fake_llm.py --port PORT --log requests.jsonl --marker TEXT
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

LOCK = threading.Lock()
STATE: dict[str, Any] = {"log": None, "marker": "MARK"}
ARGS_KEYS = ("text",)


def pick_tool(names: list[str]) -> str | None:
    for n in names:
        if n.endswith("echo"):
            return n
    return None


def log(entry: dict[str, Any]) -> None:
    if STATE["log"] is None:
        return
    with LOCK, open(STATE["log"], "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    # -- plumbing ---------------------------------------------------------
    def _json(self, status: int, body: Any) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _sse(self, events: list[tuple[str | None, Any]]) -> None:
        chunks = []
        for name, data in events:
            line = "" if name is None else f"event: {name}\n"
            payload = data if isinstance(data, str) else json.dumps(data)
            chunks.append(f"{line}data: {payload}\n\n")
        raw = "".join(chunks).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        log({"method": "GET", "path": self.path})
        if self.path.rstrip("/").endswith("/models"):
            self._json(
                200,
                {
                    "object": "list",
                    "data": [{"id": "fake-model", "object": "model", "owned_by": "e2e"}],
                    "models": [{"name": "models/fake-model"}],
                },
            )
            return
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            req = {}
        path = self.path.split("?")[0]
        if path.endswith("/chat/completions"):
            self.chat(req)
        elif path.endswith("/responses"):
            self.openai_responses(req)
        elif path.endswith("/messages/count_tokens"):
            self._json(200, {"input_tokens": 10})
        elif path.endswith("/messages"):
            self.anthropic(req)
        elif ":countTokens" in path:
            self._json(200, {"totalTokens": 10})
        elif ":streamGenerateContent" in path or ":generateContent" in path:
            self.gemini(req, stream=":streamGenerateContent" in path)
        else:
            log({"method": "POST", "path": path, "unhandled": True})
            self._json(404, {"error": {"message": f"unhandled {path}"}})

    def _decide(self, api: str, path: str, tools: list[str], has_result: bool) -> str | None:
        tool = None if has_result else pick_tool(tools)
        log({"api": api, "path": path, "tools": tools, "has_result": has_result, "call": tool})
        return tool

    def _args(self) -> dict[str, str]:
        return {"text": str(STATE["marker"])}

    # -- OpenAI Chat Completions -----------------------------------------
    def chat(self, req: dict[str, Any]) -> None:
        tools = [t.get("function", {}).get("name", "") for t in req.get("tools") or []]
        has_result = any(m.get("role") == "tool" for m in req.get("messages", []))
        tool = self._decide("chat", self.path, tools, has_result)
        model = req.get("model", "fake-model")
        usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
        if tool:
            call = {
                "index": 0,
                "id": "call_e2e_1",
                "type": "function",
                "function": {"name": tool, "arguments": json.dumps(self._args())},
            }
            message: dict[str, Any] = {"role": "assistant", "content": None, "tool_calls": [call]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "DONE"}
            finish = "stop"
        if not req.get("stream"):
            message.get("tool_calls", [{}])[0].pop("index", None)
            self._json(
                200,
                {
                    "id": "chatcmpl-e2e",
                    "object": "chat.completion",
                    "created": 1798000000,
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                },
            )
            return
        base = {"id": "chatcmpl-e2e", "object": "chat.completion.chunk", "created": 1798000000}
        base["model"] = model
        delta = {k: v for k, v in message.items() if v is not None}
        self._sse(
            [
                (None, {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}),
                (
                    None,
                    {
                        **base,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                        "usage": usage,
                    },
                ),
                (None, "[DONE]"),
            ]
        )

    # -- OpenAI Responses --------------------------------------------------
    def openai_responses(self, req: dict[str, Any]) -> None:
        tools: list[str] = []
        for t in req.get("tools") or []:
            if t.get("type") == "function":
                tools.append(t.get("name", ""))
            elif t.get("type") == "namespace":
                ns = t.get("name", "")
                tools += [f"{ns}{x.get('name', '')}" for x in t.get("tools", [])]
        items = req.get("input") or []
        has_result = any(
            isinstance(i, dict) and i.get("type") == "function_call_output" for i in items
        )
        tool = self._decide("responses", self.path, tools, has_result)
        usage = {
            "input_tokens": 10,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 2,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 12,
        }
        if tool:
            item: dict[str, Any] = {
                "type": "function_call",
                "id": "fc_e2e_1",
                "call_id": "call_e2e_1",
                "name": tool,
                "arguments": json.dumps(self._args()),
                "status": "completed",
            }
            for t in req.get("tools") or []:
                if t.get("type") == "namespace" and tool.startswith(t.get("name", "")):
                    item["namespace"] = t["name"]
                    item["name"] = tool[len(t["name"]) :]
        else:
            item = {
                "type": "message",
                "id": "msg_e2e_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "DONE", "annotations": []}],
            }
        resp = {"id": "resp_e2e", "object": "response", "status": "in_progress", "output": []}
        done = {**resp, "status": "completed", "output": [item], "usage": usage}
        self._sse(
            [
                ("response.created", {"type": "response.created", "response": resp}),
                (
                    "response.output_item.added",
                    {"type": "response.output_item.added", "output_index": 0, "item": item},
                ),
                (
                    "response.output_item.done",
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                ),
                ("response.completed", {"type": "response.completed", "response": done}),
            ]
        )

    # -- Anthropic Messages ------------------------------------------------
    def anthropic(self, req: dict[str, Any]) -> None:
        tools = [t.get("name", "") for t in req.get("tools") or []]
        has_result = any(
            isinstance(m.get("content"), list)
            and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
            for m in req.get("messages", [])
        )
        tool = self._decide("anthropic", self.path, tools, has_result)
        model = req.get("model", "fake-model")
        if tool:
            block: dict[str, Any] = {
                "type": "tool_use",
                "id": "toolu_e2e_1",
                "name": tool,
                "input": self._args(),
            }
            stop = "tool_use"
        else:
            block = {"type": "text", "text": "DONE"}
            stop = "end_turn"
        message = {
            "id": "msg_e2e",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [block],
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 2},
        }
        if not req.get("stream"):
            self._json(200, message)
            return
        start: dict[str, Any] = {**message, "content": [], "stop_reason": None}
        if tool:
            first = {**block, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(self._args())}
        else:
            first = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": "DONE"}
        self._sse(
            [
                ("message_start", {"type": "message_start", "message": start}),
                (
                    "content_block_start",
                    {"type": "content_block_start", "index": 0, "content_block": first},
                ),
                (
                    "content_block_delta",
                    {"type": "content_block_delta", "index": 0, "delta": delta},
                ),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                (
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": stop, "stop_sequence": None},
                        "usage": {"output_tokens": 2},
                    },
                ),
                ("message_stop", {"type": "message_stop"}),
            ]
        )

    # -- Gemini ------------------------------------------------------------
    def gemini(self, req: dict[str, Any], stream: bool) -> None:
        tools = [
            f.get("name", "")
            for t in req.get("tools") or []
            for f in t.get("functionDeclarations") or []
        ]
        has_result = any(
            "functionResponse" in p
            for c in req.get("contents", [])
            for p in c.get("parts", [])
            if isinstance(p, dict)
        )
        tool = self._decide("gemini", self.path, tools, has_result)
        part: dict[str, Any] = (
            {"functionCall": {"name": tool, "args": self._args()}} if tool else {"text": "DONE"}
        )
        body = {
            "candidates": [
                {"content": {"role": "model", "parts": [part]}, "finishReason": "STOP", "index": 0}
            ],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 2,
                "totalTokenCount": 12,
            },
            "modelVersion": "fake-model",
        }
        if stream:
            self._sse([(None, body)])
        else:
            self._json(200, body)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--log")
    parser.add_argument("--marker", default="MARK")
    args = parser.parse_args()
    STATE["log"] = args.log
    STATE["marker"] = args.marker
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
