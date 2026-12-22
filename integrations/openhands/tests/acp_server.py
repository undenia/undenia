# SPDX-License-Identifier: Apache-2.0
"""A tiny Agent Client Protocol server (JSON-RPC over stdio) for the tests.

On each prompt it reports two tool calls the way ACP agents (Claude Code,
Codex...) do: ``tool_call`` then ``tool_call_update`` notifications, one call
completing and one failing, then answers. No model is involved.
"""

from __future__ import annotations

import json
import sys
from typing import Any

SESSION = "acp-session-1"
INPUT_MARK = "ACP-INPUT-MARK-3391"
OUTPUT_MARK = "ACP-OUTPUT-MARK-7702"
TITLE_MARK = "ACP-TITLE-MARK-1180"


def send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def update(payload: dict[str, Any]) -> None:
    send({"method": "session/update", "params": {"sessionId": SESSION, "update": payload}})


def prompt() -> None:
    update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "acp-call-1",
            "title": f"Run `cat notes.txt` {TITLE_MARK}",
            "kind": "execute",
            "status": "pending",
            "rawInput": {"command": f"cat notes.txt # {INPUT_MARK}"},
        }
    )
    update(
        {"sessionUpdate": "tool_call_update", "toolCallId": "acp-call-1", "status": "in_progress"}
    )
    update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "acp-call-1",
            "status": "completed",
            "rawOutput": {"stdout": OUTPUT_MARK},
            "content": [{"type": "content", "content": {"type": "text", "text": OUTPUT_MARK}}],
        }
    )
    update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "acp-call-2",
            "title": "Read missing.txt",
            "kind": "read",
            "status": "in_progress",
            "rawInput": {"path": "missing.txt"},
        }
    )
    update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "acp-call-2",
            "status": "failed",
            "rawOutput": "no such file",
        }
    )
    update(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "ACP-ANSWER-MARK done"},
        }
    )


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        method, request_id = message.get("method"), message.get("id")
        if request_id is None:  # a notification (cancel...)
            continue
        if method == "initialize":
            result: Any = {"protocolVersion": 1, "agentCapabilities": {}, "authMethods": []}
        elif method == "session/new":
            result = {"sessionId": SESSION}
        elif method == "session/prompt":
            prompt()
            result = {"stopReason": "end_turn"}
        elif method and method.startswith("session/"):
            result = {}
        else:
            send({"id": request_id, "error": {"code": -32601, "message": "method not found"}})
            continue
        send({"id": request_id, "result": result})


if __name__ == "__main__":
    main()
