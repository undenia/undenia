# SPDX-License-Identifier: Apache-2.0
"""The terminal and file editor of openhands-tools, really run in a temporary workspace.

openhands-tools is installed in CI only (it pulls an LGPL package, kept out of
the lock file); these tests are skipped without it.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("openhands.tools.terminal")

from openhands_undenia import Recorder, instrument, uninstrument

from . import scenario
from .conftest import FakeProvider, MemoryTransport, tool_call

pytestmark = pytest.mark.tools


@pytest.fixture
def recording(transport: MemoryTransport) -> Iterator[Recorder]:
    import openhands.tools.file_editor
    import openhands.tools.terminal  # noqa: F401 - registers the tools

    rec = instrument(transport=transport, flush_interval=0.01)
    yield rec
    uninstrument(timeout=2.0)


def test_terminal_and_file_editor(
    recording: Recorder, transport: MemoryTransport, provider: FakeProvider, tmp_path: Path
) -> None:
    cid = uuid.uuid4()
    target = tmp_path / "b.txt"
    scenario.run(
        provider,
        tmp_path,
        [
            {"tool_calls": [tool_call("c1", "terminal", {"command": "echo OUT-MARK-77 > o.txt"})]},
            {"tool_calls": [tool_call("c2", "terminal", {"command": "bash -c 'exit 3'"})]},
            {
                "tool_calls": [
                    tool_call(
                        "c3",
                        "file_editor",
                        {"command": "create", "path": str(target), "file_text": "FILE-MARK-55"},
                    )
                ]
            },
            scenario.finish(),
        ],
        tools=("terminal", "file_editor"),
        conversation_id=cid,
    )
    assert (tmp_path / "o.txt").read_text().strip() == "OUT-MARK-77"
    assert target.read_text() == "FILE-MARK-55"
    deadline = time.monotonic() + 10
    while len([e for e in transport.events if e["kind"] == "llm.response"]) < 4:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    recording.flush(2.0)
    results = {
        e["data"]["call_id"]: e["data"] for e in transport.events if e["kind"] == "mcp.result"
    }
    assert results["c1"]["exit_code"] == 0
    assert results["c1"]["observation_type"] == "TerminalObservation"
    assert results["c2"]["exit_code"] == 3
    assert results["c3"]["observation_type"] == "FileEditorObservation"
    calls = {e["data"]["call_id"]: e["data"] for e in transport.events if e["kind"] == "mcp.call"}
    assert calls["c1"]["action_type"] == "TerminalAction"
    assert calls["c3"]["action_type"] == "FileEditorAction"
    assert {e["agent"]["id"] for e in transport.events} == {str(cid)}
    for secret in (
        b"OUT-MARK-77",
        b"FILE-MARK-55",
        scenario.PROMPT.encode(),
        str(tmp_path).encode(),
    ):
        assert secret not in transport.raw
