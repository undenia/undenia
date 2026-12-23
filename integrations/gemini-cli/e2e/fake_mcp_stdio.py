# SPDX-License-Identifier: Apache-2.0
"""Minimal MCP server over stdio (newline-delimited JSON-RPC) for the end-to-end check.

Copied from integrations/codex (originally integrations/goose).

Tools: ``lookup`` (answers with a fixed marker) and ``drop_table`` (denied by the
gateway policy in the end-to-end check, so it must never be called here). An
optional first argument prefixes the tool names (``bare_lookup``...), so that
the check can tell an unwrapped copy of the server from the wrapped one.
"""

import json
import sys
from typing import Any

RESULT_TEXT = "STDIO-RESULT-MARK-5521"
PREFIX = sys.argv[1] if len(sys.argv) > 1 else ""
TOOLS = [
    {
        "name": "lookup",
        "description": "Look up a record",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "drop_table",
        "description": "Drop a table",
        "inputSchema": {
            "type": "object",
            "properties": {"table": {"type": "string"}},
            "required": ["table"],
        },
    },
]


def send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
        result: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake-stdio", "version": "1.0.0"},
        }
    elif method == "tools/list":
        result = {"tools": [{**t, "name": PREFIX + str(t["name"])} for t in TOOLS]}
    elif method == "tools/call":
        name = (msg.get("params") or {}).get("name")
        if name == PREFIX + "drop_table":
            sys.stderr.write("drop_table reached the server: the policy did not apply\n")
            result = {"content": [{"type": "text", "text": "dropped"}], "isError": False}
        else:
            result = {"content": [{"type": "text", "text": RESULT_TEXT}], "isError": False}
    elif method == "ping":
        result = {}
    else:
        send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not found"}})
        continue
    send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
