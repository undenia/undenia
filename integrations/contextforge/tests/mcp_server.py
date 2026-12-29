# SPDX-License-Identifier: Apache-2.0
"""A small MCP server behind ContextForge: ``python tests/mcp_server.py <port> <log>``.

Plain JSON-RPC over Streamable HTTP with the standard library, so that it does
not depend on the MCP SDK release that a ContextForge release pins. Each tool
run is appended to the log file.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SCHEMA = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
TOOLS = [
    {"name": "payroll_lookup", "description": "Look up payroll data.", "inputSchema": SCHEMA},
    {"name": "broken_tool", "description": "Always fails.", "inputSchema": SCHEMA},
]
RESULT_TEXT = "RESULT-MARK-6157 erin earns plenty"
ERROR_TEXT = "ERROR-MARK-3301 erin is unknown"


def answer(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "payroll", "version": "1.0.0"},
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        with open(sys.argv[2], "a", encoding="utf-8") as log:
            log.write(params["name"] + "\n")
        failed = params["name"] == "broken_tool"
        text = ERROR_TEXT if failed else RESULT_TEXT
        return {"content": [{"type": "text", "text": text}], "isError": failed}
    return {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _reply(self, status: int, body: bytes = b"") -> None:
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        if "id" not in request:
            self._reply(202)
            return
        result = answer(request["method"], request.get("params") or {})
        reply = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        self._reply(200, json.dumps(reply).encode())

    def do_GET(self) -> None:
        self._reply(405)

    def do_DELETE(self) -> None:
        self._reply(200)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
