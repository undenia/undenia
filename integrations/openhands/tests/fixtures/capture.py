# SPDX-License-Identifier: Apache-2.0
"""Regenerates ``events.json``: real OpenHands events, content replaced.

Runs a conversation with the real SDK (and the terminal and file editor tools
of ``openhands-tools`` when installed) against the fake provider, keeps the
members the connector reads, and replaces prompts, notes, outputs, paths and
host details with placeholders. Also writes ``acp_events.json``, the events
of an ``ACPAgent`` conversation with ``tests/acp_server.py``. Run from
integrations/openhands::

    uv run --no-sync python -m tests.fixtures.capture
"""

from __future__ import annotations

import json
import re
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Any

from openhands_undenia._recorder import to_jsonable

from .. import scenario
from ..conftest import FakeProvider, tool_call

OUT = Path(__file__).with_name("events.json")
ACP_OUT = Path(__file__).with_name("acp_events.json")


def scrub(value: Any, workspace: str) -> Any:
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in {"hostname", "username", "py_interpreter_path", "working_dir"}:
                out[k] = "<replaced>"
            else:
                out[k] = scrub(v, workspace)
        return out
    if isinstance(value, list):
        return [scrub(v, workspace) for v in value]
    if isinstance(value, str):
        value = value.replace(workspace, "/workspace")
        return re.sub(r"[A-Z][A-Z-]*MARK(-\d+)?", "<content>", value)
    return value


def main() -> None:
    try:
        import openhands.tools.file_editor
        import openhands.tools.terminal  # noqa: F401

        tools: tuple[str, ...] = ("write_note", "terminal", "file_editor")
    except ImportError:
        tools = ("write_note",)
    provider = FakeProvider()
    provider.start()
    workspace = Path(tempfile.mkdtemp(prefix="oh-capture-"))
    script: list[dict[str, Any] | int] = [
        scenario.write_note("call_1", "a.txt"),
        scenario.write_note("call_2", "../escape.txt"),
        {"tool_calls": [tool_call("call_3", "no_such_tool", {"x": 1})]},
        {"tool_calls": [tool_call("call_4", "lookup", {"key": "k1"})]},
        {"tool_calls": [tool_call("call_5", "lookup", {"key": "missing"})]},
    ]
    if "terminal" in tools:
        script += [
            {"tool_calls": [tool_call("call_6", "terminal", {"command": "echo OUT-MARK-1"})]},
            {"tool_calls": [tool_call("call_7", "terminal", {"command": "false"})]},
            {
                "tool_calls": [
                    tool_call(
                        "call_8",
                        "file_editor",
                        {
                            "command": "create",
                            "path": f"{workspace}/b.txt",
                            "file_text": "FILE-MARK-2",
                        },
                    )
                ]
            },
        ]
    script.append(scenario.finish())
    events: list[Any] = []
    scenario.run(provider, workspace, script, callbacks=[events.append], mcp=True, tools=tools)
    provider.stop()
    dumped = [scrub(dict(to_jsonable(e) or {}), str(workspace)) for e in events]
    OUT.write_text(
        json.dumps(
            {"openhands_sdk": version("openhands-sdk"), "events": dumped}, indent=1, sort_keys=True
        )
        + "\n"
    )
    print(f"{len(dumped)} events written to {OUT}")
    capture_acp()


def capture_acp() -> None:
    """The events of an ACPAgent conversation with the tests' fake ACP server."""
    workspace = Path(tempfile.mkdtemp(prefix="oh-capture-acp-"))
    events: list[Any] = []
    scenario.run_acp(workspace, callbacks=[events.append])
    dumped = [scrub(dict(to_jsonable(e) or {}), str(workspace)) for e in events]
    ACP_OUT.write_text(
        json.dumps(
            {"openhands_sdk": version("openhands-sdk"), "events": dumped}, indent=1, sort_keys=True
        )
        + "\n"
    )
    print(f"{len(dumped)} events written to {ACP_OUT}")


if __name__ == "__main__":
    main()
