# SPDX-License-Identifier: Apache-2.0
"""A fake MCP server over stdio, without dependencies: ``lookup`` answers, ``broken`` fails."""

import json
import sys

RESULT_TEXT = "SECRET-RESULT"
SCHEMA = {"type": "object", "properties": {"id": {"type": "string"}}}

for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    method, params = message.get("method"), message.get("params") or {}
    result: dict[str, object] = {}
    if method == "initialize":
        result = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "records", "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {"name": n, "description": n, "inputSchema": SCHEMA} for n in ("lookup", "broken")
            ]
        }
    elif method == "tools/call":
        text = f"{RESULT_TEXT} {params['arguments'].get('id')}"
        result = {
            "content": [{"type": "text", "text": text}],
            "isError": params["name"] == "broken",
        }
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
