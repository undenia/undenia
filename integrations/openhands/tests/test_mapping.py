# SPDX-License-Identifier: Apache-2.0
"""The mapping, on events recorded from a real OpenHands conversation (content replaced)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from undenia.client import content_sha256, sanitize_data

from openhands_undenia import SERVER, PendingCall, build_events
from openhands_undenia._mapping import agent_name_for, cut, event_time

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "events.json").read_text())
EVENTS: list[dict[str, Any]] = FIXTURE["events"]


def by(kind: str, tool: str | None = None) -> list[dict[str, Any]]:
    return [e for e in EVENTS if e["kind"] == kind and (tool is None or e["tool_name"] == tool)]


def pair(tool: str, index: int = 0) -> tuple[dict[str, Any], dict[str, Any]]:
    action = by("ActionEvent", tool)[index]
    results = [e for e in EVENTS if e.get("action_id") == action["id"]]
    if not results:  # AgentErrorEvent of a call that could not run
        results = [
            e
            for e in EVENTS
            if e["kind"] == "AgentErrorEvent" and e["tool_call_id"] == action["tool_call_id"]
        ]
    return action, results[0]


def map_pair(tool: str, index: int = 0) -> tuple[dict[str, Any], dict[str, Any]]:
    action, result = pair(tool, index)
    calls, pending = build_events(
        action, conversation_id="conv-1", agent_class="Agent", openhands_version="1.73.1"
    )
    assert pending is not None
    results, nothing = build_events(
        result,
        conversation_id="conv-1",
        agent_class="Agent",
        openhands_version="1.73.1",
        pending=pending,
    )
    assert nothing is None
    assert [c.kind for c in calls] == ["mcp.call"]
    assert [r.kind for r in results] == ["mcp.result"]
    return calls[0].data, results[0].data


def test_messages_and_system_prompt_are_not_tool_activity() -> None:
    for kind in ("SystemPromptEvent", "MessageEvent"):
        for event in by(kind):
            assert build_events(event) == ([], None)
    assert build_events({}) == ([], None)


def test_builtin_tool_call_and_result() -> None:
    call, result = map_pair("write_note")
    action, observation = pair("write_note")
    assert call["server"] == SERVER == "openhands:runtime"
    assert call["tool"] == "write_note"
    assert call["call_id"] == "call_1"
    assert call["event_id"] == action["id"]
    assert call["action_type"] == "WriteNoteAction"
    assert call["tool_kind"] == "builtin"
    assert call["conversation_id"] == "conv-1"
    assert call["agent_class"] == "Agent"
    assert call["via"] == {"name": "openhands", "version": "1.73.1"}
    assert call["args_sha256"] == content_sha256(action["action"])
    assert call["llm_response_id"] == action["llm_response_id"]
    assert call["started_at"].endswith("Z")
    assert result["action_id"] == action["id"]
    assert result["args_sha256"] == call["args_sha256"]
    assert result["result_sha256"] == content_sha256(observation["observation"])
    assert result["observation_type"] == "WriteNoteObservation"
    assert "error" not in result
    assert result["duration_ms"] >= 0
    assert "source" not in call and "source" not in result


def test_tool_error_is_flagged() -> None:
    _, result = map_pair("write_note", 1)
    assert result["error"] == "tool_error"


def test_call_that_could_not_run() -> None:
    call, result = map_pair("no_such_tool")
    action, error = pair("no_such_tool")
    assert call["executable"] is False
    assert "action_type" not in call
    assert call["args_sha256"] == content_sha256(action["tool_call"]["arguments"])
    assert result["error"] == "agent_error"
    assert result["result_sha256"] == content_sha256(error["error"])


def test_mcp_tool() -> None:
    call, result = map_pair("lookup")
    assert call["tool_kind"] == "mcp" and result["tool_kind"] == "mcp"
    assert call["action_type"] == "MCPToolAction"
    assert result["observation_type"] == "MCPToolObservation"
    _, failed = map_pair("lookup", 1)
    assert failed["error"] == "tool_error"


def test_mcp_result_without_its_action() -> None:
    _, observation = pair("lookup")
    [result], _ = build_events(observation)
    assert result.data["tool_kind"] == "mcp"
    assert "args_sha256" not in result.data
    assert "duration_ms" not in result.data


@pytest.mark.skipif(not by("ActionEvent", "terminal"), reason="fixture without openhands-tools")
def test_terminal_exit_code() -> None:
    call, result = map_pair("terminal")
    assert call["action_type"] == "TerminalAction"
    assert result["exit_code"] == 0
    _, failed = map_pair("terminal", 1)
    assert failed["exit_code"] == 1
    assert "error" not in failed  # a non-zero exit code is not a tool error in OpenHands
    file_call, _ = map_pair("file_editor")
    assert file_call["action_type"] == "FileEditorAction"


def test_finish_is_recorded_too() -> None:
    call, result = map_pair("finish")
    assert call["action_type"] == "FinishAction"
    assert result["observation_type"] == "FinishObservation"


def test_user_reject_observation() -> None:
    event = {
        "id": "e2",
        "kind": "UserRejectObservation",
        "timestamp": "2026-12-22T10:00:01",
        "tool_name": "terminal",
        "tool_call_id": "c1",
        "action_id": "e1",
        "rejection_reason": "REASON-TEXT not allowed",
        "rejection_source": "user",
    }
    pending = PendingCall("hash", event_time({"timestamp": "2026-12-22T10:00:00"}), "builtin")
    [result], _ = build_events(event, pending=pending)
    assert result.data["error"] == "rejected"
    assert result.data["rejection_source"] == "user"
    assert result.data["result_sha256"] == content_sha256("REASON-TEXT not allowed")
    assert result.data["duration_ms"] == 1000
    assert "REASON-TEXT" not in json.dumps(result.data)


def test_odd_values() -> None:
    event = {
        "id": "x" * 400,
        "kind": "ActionEvent",
        "timestamp": "not a date",
        "tool_name": "t" * 400,
        "tool_call_id": None,
        "action": {"kind": "SomeAction", "value": float("nan")},
        "security_risk": "weird",
        "llm_response_id": "",
    }
    [call], pending = build_events(event)
    assert len(call.data["event_id"]) == 256
    assert len(call.data["tool"]) == 256
    assert call.data["call_id"] == ""
    assert "started_at" not in call.data
    assert "security_risk" not in call.data
    assert "llm_response_id" not in call.data
    assert pending is not None and pending.started is None
    assert call.data["via"] == {"name": "openhands"}
    # A result earlier than its action (clock change) gets no duration.
    later = PendingCall("h", event_time({"timestamp": "2030-01-01T00:00:00Z"}), "builtin")
    [result], _ = build_events(
        {"kind": "AgentErrorEvent", "timestamp": "2026-01-01T00:00:00Z", "cancelled": True},
        pending=later,
    )
    assert "duration_ms" not in result.data
    assert result.data["cancelled"] is True
    assert result.data["tool"] == "unknown"


def test_security_risk_label() -> None:
    action, _ = pair("write_note")
    [call], _ = build_events({**action, "security_risk": "high"})
    assert call.data["security_risk"] == "HIGH"


def test_helpers() -> None:
    assert agent_name_for(None) == "OpenHands"
    assert agent_name_for("CodeActAgent") == "OpenHands CodeActAgent"
    assert cut("é" * 3, 3) == "é"
    assert event_time({}) is None


def test_sanitizer_keeps_every_member() -> None:
    """No member name of the mapping is one the SDK would rewrite as a hash."""
    for tool in ("write_note", "lookup", "no_such_tool", "finish"):
        call, result = map_pair(tool)
        assert sanitize_data(call) == call
        assert sanitize_data(result) == result
