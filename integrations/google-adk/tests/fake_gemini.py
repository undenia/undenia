# SPDX-License-Identifier: Apache-2.0
"""A small Gemini API (``generativelanguage``) look-alike for tests.

ADK's own ``Gemini`` model class talks to it through ``google-genai`` when
``GOOGLE_GEMINI_BASE_URL`` points here, so the tests run the real ADK model
path (request building, streaming, response parsing) without a network or a
Google key.

It answers like a model that uses tools: when the request declares function
tools and no function response is in the contents yet, it calls the first
one with :data:`TOOL_ARG_VALUE` as its first parameter; otherwise it answers :data:`ANSWER_TEXT`.
``streamGenerateContent?alt=sse`` streams the answer in two chunks. The model
``gemini-fail-model`` gets HTTP 400.

Used by the integration tests, the fixture capture and ``e2e/run.py``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER_TEXT = "ANSWER-MARK-5521 the forecast is sunny"
TOOL_ARG_VALUE = "ARG-MARK-9034 street of bob"
FAIL_MODEL = "gemini-fail-model"
FAKE_KEY = "fake-gemini-key-for-tests"
MODEL_VERSION = "fake-gemini-001"


def _usage(prompt: int, answer: int) -> dict[str, Any]:
    return {
        "promptTokenCount": prompt,
        "candidatesTokenCount": answer,
        "totalTokenCount": prompt + answer,
        "cachedContentTokenCount": 2,
        "thoughtsTokenCount": 1,
    }


def _functions(request: dict[str, Any]) -> list[tuple[str, str]]:
    """``(name, first parameter)`` of each declared function."""
    out: list[tuple[str, str]] = []
    for tool in request.get("tools") or []:
        for decl in (tool or {}).get("functionDeclarations") or []:
            name = (decl or {}).get("name")
            if not isinstance(name, str):
                continue
            schema = decl.get("parameters") or decl.get("parametersJsonSchema") or {}
            required = schema.get("required") or list(schema.get("properties") or {})
            out.append((name, str(required[0]) if required else "query"))
    return out


def _has_function_response(request: dict[str, Any]) -> bool:
    for content in request.get("contents") or []:
        for part in (content or {}).get("parts") or []:
            if isinstance(part, dict) and part.get("functionResponse"):
                return True
    return False


def _candidate(parts: list[dict[str, Any]], finish: str | None) -> dict[str, Any]:
    out: dict[str, Any] = {"content": {"role": "model", "parts": parts}, "index": 0}
    if finish:
        out["finishReason"] = finish
    return out


class FakeGeminiHandler(BaseHTTPRequestHandler):
    counter = 0
    lock = threading.Lock()
    seen_models: list[str] = []  # noqa: RUF012 - shared on purpose

    def log_message(self, *args: Any) -> None:
        return

    def _next_id(self) -> str:
        with FakeGeminiHandler.lock:
            FakeGeminiHandler.counter += 1
            return f"resp-{FakeGeminiHandler.counter}"

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        # /v1beta/models/<model>:generateContent or :streamGenerateContent?alt=sse
        path = self.path.split("?", 1)[0]
        target = path.rsplit("/", 1)[-1]
        model, _, method = target.partition(":")
        FakeGeminiHandler.seen_models.append(model)
        if self.headers.get("x-goog-api-key") != FAKE_KEY:
            self._json(
                401, {"error": {"code": 401, "message": "bad key", "status": "UNAUTHENTICATED"}}
            )
            return
        if model == FAIL_MODEL:
            self._json(
                400,
                {"error": {"code": 400, "message": "model refused", "status": "INVALID_ARGUMENT"}},
            )
            return
        functions = _functions(request)
        response_id = self._next_id()
        parts: list[dict[str, Any]]
        if functions and not _has_function_response(request):
            name, param = functions[0]
            parts = [{"functionCall": {"name": name, "args": {param: TOOL_ARG_VALUE}}}]
        else:
            parts = [{"text": ANSWER_TEXT}]
        if method == "streamGenerateContent":
            self._stream(parts, response_id)
            return
        self._json(
            200,
            {
                "candidates": [_candidate(parts, "STOP")],
                "usageMetadata": _usage(11, 3),
                "modelVersion": MODEL_VERSION,
                "responseId": response_id,
            },
        )

    def _stream(self, parts: list[dict[str, Any]], response_id: str) -> None:
        chunks: list[dict[str, Any]] = []
        text = parts[0].get("text")
        if isinstance(text, str):
            half = len(text) // 2
            chunks.append(
                {
                    "candidates": [_candidate([{"text": text[:half]}], None)],
                    "modelVersion": MODEL_VERSION,
                    "responseId": response_id,
                }
            )
            parts = [{"text": text[half:]}]
        chunks.append(
            {
                "candidates": [_candidate(parts, "STOP")],
                "usageMetadata": _usage(11, 3),
                "modelVersion": MODEL_VERSION,
                "responseId": response_id,
            }
        )
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for chunk in chunks:
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\r\n\r\n")
            self.wfile.flush()

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@contextmanager
def serve() -> Iterator[str]:
    """Run the fake Gemini API on loopback; yields its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGeminiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
