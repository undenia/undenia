# SPDX-License-Identifier: Apache-2.0
"""Minimal MCP server over stdio for the wrapper end-to-end test."""
import json
import sys

TOOLS = [
    {"name": "echo", "description": "Echo text", "inputSchema": {"type": "object"}},
    {"name": "drop_table", "description": "Drop a table", "inputSchema": {"type": "object"}},
]


def reply(msg_id, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if "id" not in msg:
        continue
    if method == "initialize":
        reply(msg["id"], {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake-stdio", "version": "1.0.0"},
        })
    elif method == "tools/list":
        reply(msg["id"], {"tools": TOOLS})
    elif method == "tools/call":
        text = (msg.get("params", {}).get("arguments") or {}).get("text", "done")
        reply(msg["id"], {"content": [{"type": "text", "text": text}], "isError": False})
    elif method == "ping":
        reply(msg["id"], {})
    else:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                     "error": {"code": -32601, "message": "not found"}}) + "\n")
        sys.stdout.flush()
