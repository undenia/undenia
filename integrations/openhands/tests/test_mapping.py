# SPDX-License-Identifier: Apache-2.0
"""The mapping, on events recorded from a real OpenHands conversation (content replaced)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from undenia.client import content_sha256, sanitize_data

from openhands_undenia import ACP_SERVER, SERVER, PendingCall, build_events, mcp_route
from openhands_undenia._mapping import agent_name_for, cut, event_time, is_mcp_event

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "events.json").read_text())
EVENTS: list[dict[str, Any]] = FIXTURE["events"]
ACP_EVENTS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "acp_events.json").read_text()
)["events"]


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
    action, _ = pair("lookup")
    (routed,), _ = build_events(action, route=("notes", "notes_lookup"))
    assert sanitize_data(routed.data) == routed.data
    for event in acp_final():
        for declared in build_events(event)[0]:
            assert sanitize_data(declared.data) == declared.data


@pytest.mark.parametrize(
    ("tool", "servers", "server_tool", "expected"),
    [
        ("lookup", ["notes"], None, ("notes", "lookup")),
        ("lookup", ["notes"], "lookup", ("notes", "lookup")),
        ("notes_lookup", ["notes", "archive"], None, ("notes", "lookup")),
        ("notes_lookup", ["notes", "archive"], "lookup", ("notes", "lookup")),
        # A single server keeps the tool's own name, even when it has a "_".
        ("notes_lookup", ["notes"], None, ("notes", "notes_lookup")),
        ("notes_lookup", ["notes"], "notes_lookup", ("notes", "notes_lookup")),
        # The longest server name wins.
        ("a_b_c", ["a", "a_b"], None, ("a_b", "c")),
        ("a_b_c", ["a", "a_b"], "b_c", ("a", "b_c")),
        # Not decidable: no route.
        ("lookup", ["notes", "archive"], None, None),
        ("lookup", ["notes", "archive"], "lookup", None),
        ("x_lookup", ["notes", "archive"], "lookup", None),
        ("notes_", ["notes", "archive"], None, None),
        ("lookup", [], None, None),
    ],
)
def test_mcp_route(
    tool: str, servers: list[str], server_tool: str | None, expected: tuple[str, str] | None
) -> None:
    assert mcp_route(tool, servers, server_tool) == expected


def test_mcp_action_with_its_server() -> None:
    action, observation = pair("lookup")
    assert is_mcp_event(action) and is_mcp_event(observation)
    assert not is_mcp_event(pair("write_note")[0])
    agent_view = {**action, "tool_name": "notes_lookup"}
    (call,), pending = build_events(agent_view, route=("notes", "lookup"))
    assert call.data["server"] == "notes"
    assert call.data["tool"] == "lookup"
    assert call.data["agent_tool"] == "notes_lookup"
    assert pending is not None and pending.route == ("notes", "lookup")
    # The result follows its action's route.
    (result,), _ = build_events({**observation, "tool_name": "notes_lookup"}, pending=pending)
    assert (result.data["server"], result.data["tool"]) == ("notes", "lookup")
    assert result.data["agent_tool"] == "notes_lookup"
    # Same name on the server: no agent_tool.
    (same,), _ = build_events(action, route=("notes", "lookup"))
    assert "agent_tool" not in same.data


def acp_final() -> list[dict[str, Any]]:
    return [
        e
        for e in ACP_EVENTS
        if e["kind"] == "ACPToolCallEvent" and e["status"] in {"completed", "failed"}
    ]


def test_acp_updates_before_the_final_state() -> None:
    first = next(e for e in ACP_EVENTS if e["kind"] == "ACPToolCallEvent")
    events, started = build_events(first)
    assert events == []
    assert started is not None and started.tool_kind == "acp"
    assert started.started == event_time(first)


def test_acp_final_state_is_one_pair() -> None:
    first, completed = (e for e in ACP_EVENTS if e.get("tool_call_id") == "acp-call-1")
    _, started = build_events(first)
    (call, result), nothing = build_events(
        completed,
        conversation_id="c",
        agent_class="ACPAgent",
        openhands_version="1.73.1",
        pending=started,
    )
    assert nothing is None
    assert (call.kind, result.kind) == ("mcp.call", "mcp.result")
    for declared in (call, result):
        assert declared.data["server"] == ACP_SERVER == "openhands:acp"
        assert declared.data["tool"] == "execute"
        assert declared.data["tool_kind"] == "acp"
        assert declared.data["call_id"] == "acp-call-1"
        assert declared.data["title_sha256"] == content_sha256(completed["title"])
        assert declared.data["acp_status"] == "completed"
        assert declared.data["via"] == {"name": "openhands", "version": "1.73.1"}
    assert call.data["args_sha256"] == content_sha256(completed["raw_input"])
    assert result.data["args_sha256"] == call.data["args_sha256"]
    assert result.data["result_sha256"] == content_sha256(
        {"raw_output": completed["raw_output"], "content": completed["content"]}
    )
    assert call.data["started_at"] and result.data["ended_at"]
    assert result.data["duration_ms"] >= 0
    assert "error" not in result.data
    text = json.dumps([call.data, result.data])
    assert "cat notes.txt" not in text and "Run" not in text


def test_acp_failed_without_updates() -> None:
    failed = next(e for e in ACP_EVENTS if e.get("status") == "failed")
    (call, result), _ = build_events(failed)
    assert result.data["error"] == "tool_error"
    assert result.data["tool"] == "read"
    assert "started_at" not in call.data and "duration_ms" not in result.data
    (_, odd), _ = build_events({"kind": "ACPToolCallEvent", "status": "completed"})
    assert odd.data["tool"] == "unknown" and odd.data["call_id"] == ""
