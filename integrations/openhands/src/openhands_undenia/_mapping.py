# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn an OpenHands conversation event into declared events.

Nothing here imports OpenHands: the functions take the JSON form of an event
(``event.model_dump(mode="json")``), so the mapping can be tested on recorded
events. See ``design/0011-openhands-connector.md`` for the rules.
"""

from __future__ import annotations

import datetime as _dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from undenia.chain import format_time
from undenia.client import content_sha256

__all__ = [
    "ACP_KIND",
    "ACP_SERVER",
    "ACTION_KINDS",
    "DEFAULT_AGENT_ID",
    "EVENT_FIELDS",
    "RESULT_KINDS",
    "SERVER",
    "DeclaredEvent",
    "PendingCall",
    "agent_name_for",
    "build_events",
    "event_time",
    "is_mcp_event",
    "mcp_route",
]

SERVER = "openhands:runtime"
#: ``server`` of tool calls run by an agent behind the Agent Client Protocol
#: (Claude Code, Codex, Gemini CLI... started by OpenHands' ``ACPAgent``).
ACP_SERVER = "openhands:acp"
DEFAULT_AGENT_ID = "openhands"

ACTION_KINDS = frozenset({"ActionEvent"})
RESULT_KINDS = frozenset({"ObservationEvent", "UserRejectObservation", "AgentErrorEvent"})
ACP_KIND = "ACPToolCallEvent"
#: ACP tool call statuses after which OpenHands sends no more updates.
ACP_FINAL = frozenset({"completed", "failed"})

# The only members of an event the connector reads. Everything else (thoughts,
# reasoning, the LLM chat replay, summaries) is never even serialized.
EVENT_FIELDS = frozenset(
    {
        "id",
        "kind",
        "timestamp",
        "source",
        "tool_name",
        "tool_call_id",
        "tool_call",
        "action",
        "action_id",
        "observation",
        "llm_response_id",
        "security_risk",
        "rejection_reason",
        "rejection_source",
        "error",
        "cancelled",
        # ACPToolCallEvent
        "title",
        "status",
        "tool_kind",
        "raw_input",
        "raw_output",
        "content",
        "is_error",
    }
)

MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
MAX_ID_BYTES = 256
EMPTY = b""
RISKS = frozenset({"LOW", "MEDIUM", "HIGH", "UNKNOWN"})


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class PendingCall:
    """What a result needs to know about its action: hash of the arguments, start time."""

    args_sha256: str
    started: _dt.datetime | None
    tool_kind: str
    #: ``(server, tool)`` of an MCP tool whose server is known.
    route: tuple[str, str] | None = None


def cut(value: str, limit: int) -> str:
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    return raw[:limit].decode("utf-8", errors="ignore")


def _str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _hash(value: object) -> str:
    if value is None:
        return content_sha256(EMPTY)
    try:
        return content_sha256(value)
    except (TypeError, ValueError):
        # Not JSON (should not happen with model_dump(mode="json")): hash its str.
        return content_sha256(str(value))


def event_time(event: Mapping[str, Any]) -> _dt.datetime | None:
    """The event's own timestamp (ISO 8601, UTC when no offset is given)."""
    text = _str(event.get("timestamp"))
    if text is None:
        return None
    try:
        when = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=_dt.UTC)


def agent_name_for(agent_class: str | None) -> str:
    return cut(f"OpenHands {agent_class}" if agent_class else "OpenHands", MAX_AGENT_NAME_BYTES)


def _tool_kind(action_type: str | None, observation_type: str | None) -> str:
    # MCP tools get a dynamic action class named MCP<Tool>Action, a subclass of
    # MCPToolAction; their observations are MCPToolObservation.
    if action_type and action_type.startswith("MCP") and action_type.endswith("Action"):
        return "mcp"
    if observation_type == "MCPToolObservation":
        return "mcp"
    return "builtin"


def is_mcp_event(event: Mapping[str, Any]) -> bool:
    """Whether an action or observation event is about an MCP tool."""
    action_type = _str(_mapping(event.get("action")).get("kind"))
    observation_type = _str(_mapping(event.get("observation")).get("kind"))
    return _tool_kind(action_type, observation_type) == "mcp"


def mcp_route(
    tool: str, servers: Sequence[str], server_tool: str | None = None
) -> tuple[str, str] | None:
    """``(server, tool name on that server)`` of an MCP tool the agent calls ``tool``.

    ``servers`` are the names of the agent's MCP configuration. OpenHands
    names the tools of a configuration with several servers
    ``<server>_<tool>``, and those of a single server by their own name.
    ``server_tool`` is the name the server knows the tool by, when OpenHands
    exposes it (``MCPToolExecutor.server_tool_name``); it settles the
    ambiguous cases. ``None`` when the server cannot be told.
    """
    names = [s for s in servers if isinstance(s, str) and s]
    if server_tool:
        if server_tool != tool:
            prefix = tool[: -len(server_tool) - 1]
            if tool.endswith(f"_{server_tool}") and prefix in names:
                return prefix, server_tool
            return None
        return (names[0], tool) if len(names) == 1 else None
    if len(names) == 1:
        return names[0], tool
    matches = [s for s in names if tool.startswith(f"{s}_") and len(tool) > len(s) + 1]
    if not matches:
        return None
    server = max(matches, key=len)
    return server, tool[len(server) + 1 :]


def _common(
    event: Mapping[str, Any],
    *,
    conversation_id: str | None,
    agent_class: str | None,
    openhands_version: str | None,
    route: tuple[str, str] | None = None,
) -> dict[str, Any]:
    tool = cut(_str(event.get("tool_name")) or "unknown", MAX_LABEL_BYTES)
    out: dict[str, Any] = {
        "server": SERVER,
        "tool": tool,
        "call_id": cut(_str(event.get("tool_call_id")) or "", MAX_ID_BYTES),
    }
    if route is not None:
        # The MCP server and the tool's own name on it, as undenia-gateway
        # records them when the server sits behind it; the name the agent saw
        # is kept when it differs.
        server, server_tool = route
        out["server"] = cut(server, MAX_LABEL_BYTES)
        out["tool"] = cut(server_tool, MAX_LABEL_BYTES)
        if out["tool"] != tool:
            out["agent_tool"] = tool
    event_id = _str(event.get("id"))
    if event_id:
        out["event_id"] = cut(event_id, MAX_ID_BYTES)
    if conversation_id:
        out["conversation_id"] = cut(conversation_id, MAX_ID_BYTES)
    if agent_class:
        out["agent_class"] = cut(agent_class, MAX_LABEL_BYTES)
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "openhands"}
    if openhands_version:
        via["version"] = cut(openhands_version, 64)
    out["via"] = via
    return out


def _call(
    event: Mapping[str, Any], common: dict[str, Any], route: tuple[str, str] | None
) -> tuple[DeclaredEvent, PendingCall]:
    action = event.get("action")
    data = dict(common)
    when = event_time(event)
    if isinstance(action, Mapping):
        action_type = _str(action.get("kind"))
        args_sha = _hash(action)
    else:
        # The model asked for a tool the agent could not run (unknown tool,
        # invalid arguments): the raw arguments the model sent are hashed.
        action_type = None
        args_sha = _hash(_mapping(event.get("tool_call")).get("arguments"))
        data["executable"] = False
    kind = _tool_kind(action_type, None)
    data["tool_kind"] = kind
    if action_type:
        data["action_type"] = cut(action_type, MAX_LABEL_BYTES)
    risk = _str(event.get("security_risk"))
    if risk and risk.upper() in RISKS:
        data["security_risk"] = risk.upper()
    response_id = _str(event.get("llm_response_id"))
    if response_id:
        data["llm_response_id"] = cut(response_id, MAX_ID_BYTES)
    if when is not None:
        data["started_at"] = format_time(when)
    data["args_sha256"] = args_sha
    return DeclaredEvent("mcp.call", data), PendingCall(args_sha, when, kind, route)


def _result(
    event: Mapping[str, Any], common: dict[str, Any], pending: PendingCall | None
) -> DeclaredEvent:
    data = dict(common)
    kind = _str(event.get("kind")) or ""
    action_id = _str(event.get("action_id"))
    if action_id:
        data["action_id"] = cut(action_id, MAX_ID_BYTES)
    observation = _mapping(event.get("observation"))
    observation_type = _str(observation.get("kind"))
    if kind == "ObservationEvent":
        result_sha = _hash(event.get("observation"))
        if observation_type:
            data["observation_type"] = cut(observation_type, MAX_LABEL_BYTES)
        if observation.get("is_error") is True:
            data["error"] = "tool_error"
        exit_code = observation.get("exit_code")
        if isinstance(exit_code, int) and not isinstance(exit_code, bool):
            data["exit_code"] = exit_code
        if observation.get("timeout") is True:
            data["timed_out"] = True
    elif kind == "UserRejectObservation":
        # The reason is free text written by a person or a hook: hashed only.
        result_sha = _hash(event.get("rejection_reason"))
        data["error"] = "rejected"
        source = _str(event.get("rejection_source"))
        if source:
            data["rejection_source"] = cut(source, MAX_LABEL_BYTES)
    else:  # AgentErrorEvent: the tool call failed before or while running
        result_sha = _hash(event.get("error"))
        data["error"] = "agent_error"
        if event.get("cancelled") is True:
            data["cancelled"] = True
    tool_kind = _tool_kind(None, observation_type)
    if pending is not None:
        data["args_sha256"] = pending.args_sha256
        if pending.tool_kind == "mcp":
            tool_kind = "mcp"
    data["tool_kind"] = tool_kind
    when = event_time(event)
    if when is not None:
        data["ended_at"] = format_time(when)
        if pending is not None and pending.started is not None:
            elapsed = (when - pending.started).total_seconds()
            if elapsed >= 0:
                data["duration_ms"] = round(elapsed * 1000)
    data["result_sha256"] = result_sha
    return DeclaredEvent("mcp.result", data)


def _acp(
    event: Mapping[str, Any],
    *,
    conversation_id: str | None,
    agent_class: str | None,
    openhands_version: str | None,
    pending: PendingCall | None,
) -> tuple[list[DeclaredEvent], PendingCall | None]:
    """An ACP tool call: one pair, from its final state.

    OpenHands sends an ``ACPToolCallEvent`` each time the ACP server reports
    progress, with the same ``tool_call_id``. The tool already runs in the ACP
    server's process, so nothing here can refuse it: the connector waits for
    the final state (``completed`` or ``failed``) and declares the call and its
    result together. Earlier updates only give the start time.
    """
    when = event_time(event)
    status = _str(event.get("status"))
    if status not in ACP_FINAL:
        return [], PendingCall(_hash(event.get("raw_input")), when, "acp")
    common = _common(
        {"tool_name": event.get("tool_kind") or "unknown", **event},
        conversation_id=conversation_id,
        agent_class=agent_class,
        openhands_version=openhands_version,
    )
    # The ACP kind of the tool (read, edit, execute, fetch...) names it; the
    # title is free text written by the ACP server (it often holds the
    # command or the path) and is hashed only.
    common["server"] = ACP_SERVER
    common["tool_kind"] = "acp"
    common["title_sha256"] = _hash(event.get("title"))
    common["acp_status"] = status
    started = pending.started if pending is not None else None
    call = dict(common)
    call["args_sha256"] = _hash(event.get("raw_input"))
    if started is not None:
        call["started_at"] = format_time(started)
    result = dict(common)
    result["args_sha256"] = call["args_sha256"]
    if status == "failed" or event.get("is_error") is True:
        result["error"] = "tool_error"
    if when is not None:
        result["ended_at"] = format_time(when)
        if started is not None and (elapsed := (when - started).total_seconds()) >= 0:
            result["duration_ms"] = round(elapsed * 1000)
    result["result_sha256"] = _hash(
        {"raw_output": event.get("raw_output"), "content": event.get("content")}
    )
    return [DeclaredEvent("mcp.call", call), DeclaredEvent("mcp.result", result)], None


def build_events(
    event: Mapping[str, Any],
    *,
    conversation_id: str | None = None,
    agent_class: str | None = None,
    openhands_version: str | None = None,
    pending: PendingCall | None = None,
    route: tuple[str, str] | None = None,
) -> tuple[list[DeclaredEvent], PendingCall | None]:
    """Map one OpenHands event to the events to declare.

    Returns the declared events (none for events that are not tool activity,
    such as messages or state updates) and, for an action, what its result
    will need (:class:`PendingCall`). ``pending`` is what the matching action
    returned, when the caller kept it. ``route`` is the ``(server, tool)`` of
    an MCP tool whose server is known (:func:`mcp_route`); without it, the
    server is ``openhands:runtime``.

    An ``ACPToolCallEvent`` gives no events until its final state, and then
    both the call and the result; before that it returns the start time to
    keep (pass it back as ``pending``).
    """
    kind = _str(event.get("kind"))
    if kind == ACP_KIND:
        return _acp(
            event,
            conversation_id=conversation_id,
            agent_class=agent_class,
            openhands_version=openhands_version,
            pending=pending,
        )
    if kind not in ACTION_KINDS and kind not in RESULT_KINDS:
        return [], None
    if route is None and pending is not None:
        route = pending.route
    common = _common(
        event,
        conversation_id=conversation_id,
        agent_class=agent_class,
        openhands_version=openhands_version,
        route=route,
    )
    if kind in ACTION_KINDS:
        call, new_pending = _call(event, common, route)
        return [call], new_pending
    return [_result(event, common, pending)], None
