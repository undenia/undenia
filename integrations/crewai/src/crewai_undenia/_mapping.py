# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn CrewAI events into Undenia declared events.

Nothing here imports CrewAI: the functions read CrewAI events (or recorded
copies of them, as mappings) attribute by attribute, so the mapping can be
tested on fixtures. See ``design/0005-crewai-connector.md`` for the rules.
"""

from __future__ import annotations

import datetime as _dt
import enum
import json
import math
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from undenia.chain import format_time
from undenia.client import content_sha256

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "Context",
    "DeclaredEvent",
    "error_info",
    "get",
    "llm_events",
    "resolve_agent",
    "server_label",
    "to_jsonable",
    "tool_events",
]

DEFAULT_AGENT_ID = "crewai"
LOCAL_SERVER = "crewai:local"

MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
EMPTY = b""

# An error is named by its class only, never by its message, which may quote
# a prompt or a tool result. A leading word counts as a class name only when
# it looks like one.
_CLASS_NAME = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*(?:\(|:|$)")
_CLASS_SUFFIXES = ("Error", "Exception", "Failure", "Timeout", "Denied", "Refused", "Exit")
_HTTP_CODE = re.compile(r"\b(?:[Ee]rror code|[Ss]tatus(?: code)?)\s*[:=]?\s*(\d{3})\b")
_DENIED_PREFIX = "LLM call denied by"
_ENUM_REPR = re.compile(r"^<\w+\.\w+: '([^']*)'>$")


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class Context:
    """Who made a call, as resolved by the listener."""

    agent_id: str
    agent_name: str
    crewai_agent_id: str | None = None
    task_id: str | None = None
    task: str | None = None


def get(obj: object, name: str) -> Any:
    """Attribute ``name`` of a CrewAI event, or member of a recorded copy of one."""
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(name)
    try:
        return getattr(obj, name, None)
    except Exception:  # a property that raises is treated as absent
        return None


def _cut(value: str, limit: int) -> str:
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    return raw[:limit].decode("utf-8", errors="ignore")


def _str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _label(value: object) -> str | None:
    text = _str(value)
    return _cut(text, MAX_LABEL_BYTES) if text else None


def _int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and math.isfinite(value):
        return max(0, int(value))
    return 0


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of a CrewAI message list, response, tool input or output, used only to hash it.

    Pydantic objects use ``model_dump(mode="json")``, enums their value;
    unknown objects become their ``str``. The result is hashed with RFC 8785,
    so key order does not matter.
    """
    if _depth > 48:
        return "<nested too deeply>"
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, enum.Enum):
        return to_jsonable(value.value, _depth=_depth + 1)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return content_sha256(bytes(value))
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v, _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v, _depth=_depth + 1) for v in value]
    dump = getattr(value, "model_dump", None)
    dumped: object = None
    if callable(dump):
        try:
            dumped = dump(mode="json")
        except Exception:  # an odd object is hashed by its str below
            dumped = None
    if dumped is not None:
        return to_jsonable(dumped, _depth=_depth + 1)
    return str(value)


def _hash(value: object) -> str:
    if value is None:
        return content_sha256(EMPTY)
    return content_sha256(to_jsonable(value))


def _tool_input(value: object) -> object:
    """CrewAI passes tool arguments as a JSON string in some events and a dict in others."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        if isinstance(parsed, dict):
            return parsed
    return value


def _time(value: object) -> str | None:
    if isinstance(value, str):
        try:
            value = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            # CrewAI's event timestamps are aware (UTC); a naive one is not trusted.
            return None
        return format_time(value.astimezone(_dt.UTC))
    return None


def _host(url: object) -> str | None:
    text = _str(url)
    if text is None:
        return None
    try:
        parsed = urllib.parse.urlsplit(text if "//" in text else f"//{text}")
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host:
        return None
    return f"{host}:{port}" if port else host


def resolve_agent(
    crew: str | None, role: str | None, default: str = DEFAULT_AGENT_ID
) -> tuple[str, str]:
    """Agent id and name: ``<crew>/<role>``, else ``<default>/<role>``, else ``default``."""
    role_text = _str(role)
    crew_text = _str(crew)
    if role_text is None:
        return _cut(default, MAX_AGENT_ID_BYTES), _cut(default, MAX_AGENT_NAME_BYTES)
    prefix = crew_text or default
    return (
        _cut(f"{prefix}/{role_text}", MAX_AGENT_ID_BYTES),
        _cut(role_text, MAX_AGENT_NAME_BYTES),
    )


def server_label(server_name: object) -> str:
    """A label for an MCP server that keeps no secret.

    A URL is reduced to its host (path and query can hold keys). A command
    line (stdio servers) is reduced to the file names of its first two
    words that are not options (``python server.py``, ``npx
    server-filesystem``): later arguments can hold tokens. CrewAI names a
    stdio server ``<command> <args>`` in its MCP events and
    ``<command>_<args>`` on its tools; both give the same label.
    """
    text = _str(server_name)
    if text is None:
        return "unknown"
    if "://" in text:
        return _cut(_host(text) or "unknown", MAX_LABEL_BYTES)
    if not re.search(r"[\s/\\]", text):
        return _cut(text, MAX_LABEL_BYTES)
    words = re.split(r"\s+|_(?=/|\\|[A-Za-z]:\\)", text)
    names = [re.split(r"[\\/]", w)[-1] for w in words if w and not w.startswith("-")]
    return _cut(" ".join([n for n in names if n][:2]) or "unknown", MAX_LABEL_BYTES)


def error_info(error: object) -> dict[str, Any]:
    """``error`` (a class name), ``error_code`` (an HTTP status) and the hash of the message."""
    if isinstance(error, BaseException):
        name: str | None = type(error).__name__
        message = str(error)
    else:
        message = "" if error is None else str(error)
        name = None
        text = message.strip()
        if text.startswith(_DENIED_PREFIX):
            name = "LLMCallDenied"
        else:
            found = _CLASS_NAME.match(text)
            if found and found.group(1).rsplit(".", 1)[-1].endswith(_CLASS_SUFFIXES):
                name = found.group(1)
    out: dict[str, Any] = {"error": _cut(name or "Error", MAX_LABEL_BYTES)}
    code = _HTTP_CODE.search(message)
    if code:
        out["error_code"] = code.group(1)
    if message:
        out["error_sha256"] = content_sha256(message)
    return out


def _common(
    ctx: Context, started: object, ended: object, crewai_version: str | None
) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if ctx.crewai_agent_id:
        extra["crewai_agent_id"] = _cut(ctx.crewai_agent_id, MAX_LABEL_BYTES)
    if ctx.task_id:
        extra["task_id"] = _cut(ctx.task_id, MAX_LABEL_BYTES)
    if ctx.task:
        extra["task"] = _cut(ctx.task, MAX_LABEL_BYTES)
    started_at = _time(get(started, "timestamp"))
    ended_at = _time(get(ended, "timestamp"))
    if started_at:
        extra["started_at"] = started_at
    if ended_at:
        extra["ended_at"] = ended_at
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "crewai"}
    if crewai_version:
        via["version"] = _cut(crewai_version, 64)
    extra["via"] = via
    return extra


def _usage(usage: object) -> tuple[int, int]:
    if not isinstance(usage, Mapping):
        return 0, 0
    tokens_in = _int(usage.get("prompt_tokens")) or _int(usage.get("input_tokens"))
    tokens_out = _int(usage.get("completion_tokens")) or _int(usage.get("output_tokens"))
    return tokens_in, tokens_out


def llm_events(
    start: object,
    end: object,
    *,
    ctx: Context,
    provider: str | None = None,
    api_base: str | None = None,
    failed: bool = False,
    crewai_version: str | None = None,
) -> list[DeclaredEvent]:
    """Map one model call to its ``llm.request`` / ``llm.response`` pair.

    ``start`` is the ``LLMCallStartedEvent`` and ``end`` the
    ``LLMCallCompletedEvent`` or ``LLMCallFailedEvent`` (``failed=True``).
    Either may be ``None``: an end whose start was never seen still gives a
    pair (``request_missing``), a start that never ended gives a pair marked
    ``unfinished``. Only the members listed in the design document are
    copied; messages and responses are reduced to their SHA-256.
    """
    request_id = (
        _str(get(start, "call_id"))
        or _str(get(end, "call_id"))
        or _str(get(start, "event_id"))
        or _str(get(end, "started_event_id"))
        or _str(get(end, "event_id"))
        or "unknown"
    )
    model = _label(get(start, "model")) or _label(get(end, "model")) or "unknown"
    base: dict[str, Any] = {
        **_common(ctx, start, end, crewai_version),
        "provider": _label(provider) or "unknown",
        "model": model,
        "request_id": _cut(request_id, MAX_LABEL_BYTES),
    }
    host = _host(api_base)
    if host:
        base["api_host"] = _cut(host, MAX_LABEL_BYTES)
    if isinstance(get(start, "stream"), bool):
        base["stream"] = get(start, "stream")

    request: dict[str, Any] = {}
    messages = get(start, "messages")
    if messages is None:
        messages = get(end, "messages")
    if messages is None:
        request["request_missing"] = True
    tools = get(start, "tools")
    if tools:
        request["tools_sha256"] = _hash(tools)

    response: dict[str, Any] = {}
    tokens_in, tokens_out = (0, 0) if failed else _usage(get(end, "usage"))
    if end is None:
        response["unfinished"] = True
        response_body: object = None
    elif failed:
        response.update(error_info(get(end, "error")))
        response_body = None
    else:
        response_body = get(end, "response")
        call_type = get(end, "call_type")
        call_type_text = _label(call_type.value if isinstance(call_type, enum.Enum) else call_type)
        if call_type_text and (repr_value := _ENUM_REPR.match(call_type_text)):
            call_type_text = repr_value.group(1)  # recorded copies of CrewAI 1.10 events
        if call_type_text:
            response["call_type"] = call_type_text
        finish = _label(get(end, "finish_reason"))
        if finish:
            response["finish_reason"] = _cut(finish, 64)
        response_id = _label(get(end, "response_id"))
        if response_id:
            response["response_id"] = response_id

    return [
        DeclaredEvent(
            "llm.request",
            {
                **base,
                **request,
                "body_sha256": _hash(messages),
                "tokens_in": tokens_in,
                "tokens_out": 0,
            },
        ),
        DeclaredEvent(
            "llm.response",
            {
                **base,
                **response,
                "body_sha256": _hash(response_body),
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
            },
        ),
    ]


def tool_events(
    start: object,
    end: object,
    *,
    ctx: Context,
    server: str = LOCAL_SERVER,
    tool: str | None = None,
    failed: bool = False,
    crewai_version: str | None = None,
) -> list[DeclaredEvent]:
    """Map one tool use to its ``mcp.call`` / ``mcp.result`` pair.

    ``start`` is the ``ToolUsageStartedEvent`` and ``end`` the
    ``ToolUsageFinishedEvent`` or ``ToolUsageErrorEvent`` (``failed=True``);
    either may be ``None`` as in :func:`llm_events`. Local tools use
    ``server = "crewai:local"``; MCP tools the label of their server.
    """
    call_id = (
        _str(get(start, "event_id"))
        or _str(get(end, "started_event_id"))
        or _str(get(end, "event_id"))
        or "unknown"
    )
    name = (
        _label(tool)
        or _label(get(start, "tool_name"))
        or _label(get(end, "tool_name"))
        or "unknown"
    )
    args = get(start, "tool_args")
    if args is None:
        args = get(end, "tool_args")
    args_sha = _hash(_tool_input(args))
    call: dict[str, Any] = {
        **_common(ctx, start, end, crewai_version),
        "server": _cut(server, MAX_LABEL_BYTES) or LOCAL_SERVER,
        "tool": name,
        "call_id": _cut(call_id, MAX_LABEL_BYTES),
    }
    attempts = _int(get(end, "run_attempts")) or _int(get(start, "run_attempts"))
    if attempts:
        call["run_attempts"] = attempts

    result: dict[str, Any] = {}
    result_body: object = None
    if end is None:
        result["unfinished"] = True
    elif failed:
        result.update(error_info(get(end, "error")))
    else:
        result_body = get(end, "output")
        if isinstance(get(end, "from_cache"), bool):
            result["from_cache"] = get(end, "from_cache")
        if get(end, "failure") is not None:
            # The tool returned normally but reported that it did not do the work.
            result["error"] = "ToolFailure"
    if result_body is None:
        result.setdefault("result_missing", True)
    if start is None:
        call["call_missing"] = True

    return [
        DeclaredEvent("mcp.call", {**call, "args_sha256": args_sha}),
        DeclaredEvent(
            "mcp.result",
            {
                **call,
                **result,
                "args_sha256": args_sha,
                "result_sha256": _hash(result_body),
            },
        ),
    ]
