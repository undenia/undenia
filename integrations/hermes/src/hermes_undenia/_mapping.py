# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn Hermes Agent hook arguments into declared events.

Nothing here imports Hermes, so the mapping can be tested on recorded payloads.
See ``design/0008-hermes-connector.md`` for the rules. Each function takes the
keyword arguments Hermes passes to one plugin hook and returns one
:class:`DeclaredEvent`. Bodies, messages, tool arguments and results are reduced
to their SHA-256; only the members listed in the design document are copied.
"""

from __future__ import annotations

import datetime as _dt
import math
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from undenia.chain import format_time
from undenia.client import content_sha256

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "DeclaredEvent",
    "api_error_event",
    "api_request_event",
    "api_response_event",
    "auxiliary_request_event",
    "auxiliary_response_event",
    "resolve_agent",
    "to_jsonable",
    "tool_call_event",
    "tool_result_event",
    "tool_server",
]

DEFAULT_AGENT_ID = "hermes"
# Profiles that do not name an agent: the default home and an unrecognised HERMES_HOME.
ANONYMOUS_PROFILES = frozenset({"", "default", "custom"})
# Built-in and plugin tools that are not MCP calls (SPEC §6 has no tool.* kind yet).
LOCAL_SERVER = "hermes:local"
MCP_PREFIX = "mcp__"
MCP_DELIM = "__"
MCP_TOOLSET_PREFIX = "mcp-"

MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
MAX_CODE_BYTES = 64
MAX_ID_BYTES = 256
EMPTY = b""


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


def _cut(value: str, limit: int) -> str:
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    return raw[:limit].decode("utf-8", errors="ignore")


def _str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _label(value: object, limit: int = MAX_LABEL_BYTES) -> str | None:
    text = _str(value)
    return _cut(text, limit) if text else None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _count(value: object) -> int | None:
    """A non-negative integer count, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and math.isfinite(value):
        return max(0, int(value))
    return None


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of a hook value, used only to hash it.

    Pydantic objects use ``model_dump(mode="json")``, dataclass-like objects
    their ``__dict__``; anything else becomes its ``str``. The result is hashed
    with RFC 8785, so key order does not matter.
    """
    if _depth > 48:
        return "<nested too deeply>"
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return content_sha256(bytes(value))
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v, _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v, _depth=_depth + 1) for v in value]
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            dumped = dump(mode="json")
        except Exception:  # an odd object is hashed by its str below
            dumped = None
        if dumped is not None:
            return to_jsonable(dumped, _depth=_depth + 1)
    attrs = getattr(value, "__dict__", None)
    if isinstance(attrs, dict) and attrs:
        return {
            str(k): to_jsonable(v, _depth=_depth + 1)
            for k, v in attrs.items()
            if not str(k).startswith("_")
        }
    return str(value)


def _hash(value: object) -> str:
    if value is None:
        return content_sha256(EMPTY)
    if isinstance(value, str):
        return content_sha256(value)
    return content_sha256(to_jsonable(value))


def _time(value: object) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        try:
            return format_time(_dt.datetime.fromtimestamp(float(value), _dt.UTC))
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _host(base_url: object) -> str | None:
    text = _str(base_url)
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


def _via(hermes_version: str | None) -> dict[str, Any]:
    # Not `source`: the sensor and the gateway reserve that member.
    via: dict[str, Any] = {"name": "hermes-agent"}
    if hermes_version:
        via["version"] = _cut(hermes_version, 64)
    return via


def resolve_agent(
    profile: str | None,
    agent_id: str | None = None,
    default: str = DEFAULT_AGENT_ID,
) -> tuple[str, str]:
    """Return ``(agent_id, agent_name)``.

    An explicit ``agent_id`` wins; otherwise the Hermes profile names the agent,
    except the default profile (and an unrecognised home), which use ``default``.
    """
    profile_name = _str(profile)
    chosen = _str(agent_id)
    if chosen is None:
        chosen = (
            profile_name
            if profile_name and profile_name.lower() not in ANONYMOUS_PROFILES
            else None
        )
    chosen = chosen or default
    name = f"Hermes Agent ({profile_name})" if profile_name else "Hermes Agent"
    return _cut(chosen, MAX_AGENT_ID_BYTES), _cut(name, MAX_AGENT_NAME_BYTES)


def tool_server(tool_name: str, toolset: str | None = None) -> tuple[str, str]:
    """``(server, tool)`` for a Hermes tool name.

    MCP tools are registered as ``mcp__<server>__<tool>`` in toolset
    ``mcp-<server>``; every other tool (built-in or plugin) is declared with
    server ``hermes:local``.
    """
    if tool_name.startswith(MCP_PREFIX):
        rest = tool_name[len(MCP_PREFIX) :]
        server, sep, tool = rest.partition(MCP_DELIM)
        if sep and server and tool:
            return server, tool
    if (
        toolset
        and toolset.startswith(MCP_TOOLSET_PREFIX)
        and len(toolset) > len(MCP_TOOLSET_PREFIX)
    ):
        return toolset[len(MCP_TOOLSET_PREFIX) :], tool_name
    return LOCAL_SERVER, tool_name


def _correlation(kwargs: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("session_id", "turn_id", "task_id", "platform"):
        value = _label(kwargs.get(key), MAX_ID_BYTES)
        if value:
            out[key] = value
    return out


def _request_id(kwargs: Mapping[str, Any]) -> str:
    the_id = _label(kwargs.get("api_request_id"), MAX_ID_BYTES)
    if the_id:
        return the_id
    turn = _str(kwargs.get("turn_id")) or _str(kwargs.get("session_id")) or "hermes"
    count = _count(kwargs.get("api_call_count"))
    return _cut(f"{turn}:api:{count if count is not None else 0}", MAX_ID_BYTES)


def _llm_base(kwargs: Mapping[str, Any], hermes_version: str | None) -> dict[str, Any]:
    base: dict[str, Any] = {
        **_correlation(kwargs),
        "provider": _label(kwargs.get("provider")) or "unknown",
        "model": _label(kwargs.get("model")) or "unknown",
        "request_id": _request_id(kwargs),
    }
    api_mode = _label(kwargs.get("api_mode"))
    if api_mode:
        base["api_mode"] = api_mode
    host = _host(kwargs.get("base_url"))
    if host:
        base["api_host"] = _cut(host, MAX_LABEL_BYTES)
    count = _count(kwargs.get("api_call_count"))
    if count is not None:
        base["api_call_count"] = count
    retry = _count(kwargs.get("retry_count"))
    if retry is not None:
        base["retry_count"] = retry
    started = _time(kwargs.get("started_at"))
    if started:
        base["started_at"] = started
    base["via"] = _via(hermes_version)
    return base


def _request_body(kwargs: Mapping[str, Any]) -> object:
    request = _mapping(kwargs.get("request"))
    if "body" in request:
        return request["body"]
    messages = kwargs.get("request_messages")
    if isinstance(messages, list):
        return messages
    return None


def _usage(kwargs: Mapping[str, Any]) -> tuple[int, int, dict[str, int]]:
    usage = _mapping(kwargs.get("usage")) or _mapping(_mapping(kwargs.get("response")).get("usage"))
    tokens_in = _count(usage.get("input_tokens"))
    if tokens_in is None:
        tokens_in = _count(usage.get("prompt_tokens"))
    tokens_out = _count(usage.get("output_tokens"))
    if tokens_out is None:
        tokens_out = _count(usage.get("completion_tokens"))
    extra: dict[str, int] = {}
    for key in ("cache_read_tokens", "cache_write_tokens", "reasoning_tokens"):
        value = _count(usage.get(key))
        if value:
            extra[key] = value
    return tokens_in or 0, tokens_out or 0, extra


def _response_body(kwargs: Mapping[str, Any]) -> object:
    response = kwargs.get("response")
    if isinstance(response, Mapping):
        return response
    return kwargs.get("assistant_message")


def api_request_event(
    kwargs: Mapping[str, Any], *, hermes_version: str | None = None
) -> DeclaredEvent:
    """``llm.request`` from the ``pre_api_request`` hook (one per provider attempt)."""
    data = _llm_base(kwargs, hermes_version)
    for key in ("message_count", "tool_count", "approx_input_tokens"):
        value = _count(kwargs.get(key))
        if value is not None:
            data[key] = value
    data.update(body_sha256=_hash(_request_body(kwargs)), tokens_in=0, tokens_out=0)
    return DeclaredEvent("llm.request", data)


def api_response_event(
    kwargs: Mapping[str, Any], *, hermes_version: str | None = None
) -> DeclaredEvent:
    """``llm.response`` from the ``post_api_request`` hook."""
    data = _llm_base(kwargs, hermes_version)
    tokens_in, tokens_out, usage_extra = _usage(kwargs)
    data.update(usage_extra)
    finish = _label(kwargs.get("finish_reason"), MAX_CODE_BYTES)
    if finish:
        data["finish_reason"] = finish
    response_model = _label(kwargs.get("response_model"))
    if response_model and response_model != data["model"]:
        data["response_model"] = response_model
    calls = _count(kwargs.get("assistant_tool_call_count"))
    if calls is not None:
        data["tool_call_count"] = calls
    ended = _time(kwargs.get("ended_at"))
    if ended:
        data["ended_at"] = ended
    duration = kwargs.get("api_duration")
    if isinstance(duration, (int, float)) and not isinstance(duration, bool):
        millis = _count(duration * 1000)
        if millis is not None:
            data["duration_ms"] = millis
    data.update(
        body_sha256=_hash(_response_body(kwargs)), tokens_in=tokens_in, tokens_out=tokens_out
    )
    return DeclaredEvent("llm.response", data)


def _error_members(error: object, status_code: object) -> dict[str, Any]:
    info = _mapping(error)
    name = _label(info.get("type")) or _label(info.get("error_type"))
    if name is None and isinstance(error, BaseException):
        name = type(error).__name__
    if name is None:
        name = _label(error) if isinstance(error, str) and len(error) <= 64 else None
    out: dict[str, Any] = {"error": name or "Error"}
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        out["error_code"] = str(status_code)
    return out


def api_error_event(
    kwargs: Mapping[str, Any], *, hermes_version: str | None = None
) -> DeclaredEvent:
    """``llm.response`` carrying ``error`` from the ``api_request_error`` hook.

    Only the error class, the HTTP status and Hermes' own classification are
    kept: the error message can quote the prompt or the provider's answer.
    """
    data = _llm_base(kwargs, hermes_version)
    data.update(_error_members(kwargs.get("error"), kwargs.get("status_code")))
    reason = _label(kwargs.get("reason"), MAX_CODE_BYTES)
    if reason:
        data["error_reason"] = reason
    if isinstance(kwargs.get("retryable"), bool):
        data["retryable"] = kwargs["retryable"]
    ended = _time(kwargs.get("ended_at"))
    if ended:
        data["ended_at"] = ended
    data.update(body_sha256=_hash(None), tokens_in=0, tokens_out=0)
    return DeclaredEvent("llm.response", data)


def _auxiliary(kwargs: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"auxiliary": True}
    task = _label(kwargs.get("aux_task"), MAX_CODE_BYTES)
    if task:
        out["aux_task"] = task
    return out


def auxiliary_request_event(
    kwargs: Mapping[str, Any], *, hermes_version: str | None = None
) -> DeclaredEvent:
    """``llm.request`` from ``pre_auxiliary_call`` (titling, compression, vision, ...)."""
    event = api_request_event(kwargs, hermes_version=hermes_version)
    event.data.update(_auxiliary(kwargs))
    return event


def auxiliary_response_event(
    kwargs: Mapping[str, Any], *, hermes_version: str | None = None
) -> DeclaredEvent:
    """``llm.response`` from ``post_auxiliary_call``, with ``error`` when the attempt raised."""
    if kwargs.get("error") is not None or kwargs.get("error_type") is not None:
        error = kwargs.get("error")
        if not isinstance(error, Mapping) and kwargs.get("error_type") is not None:
            error = {"type": kwargs.get("error_type")}
        event = api_error_event(
            {**kwargs, "error": error, "reason": None}, hermes_version=hermes_version
        )
    else:
        event = api_response_event(kwargs, hermes_version=hermes_version)
        if kwargs.get("streaming") is True:
            event.data["stream"] = True
    event.data.update(_auxiliary(kwargs))
    return event


def _tool_base(
    kwargs: Mapping[str, Any], toolset: str | None, hermes_version: str | None
) -> tuple[dict[str, Any], str]:
    tool_name = _str(kwargs.get("tool_name")) or "unknown"
    server, tool = tool_server(tool_name, toolset)
    args_sha = _hash(kwargs.get("args") if kwargs.get("args") is not None else {})
    call_id = _label(kwargs.get("tool_call_id"), MAX_ID_BYTES)
    if call_id is None:
        # Calls made outside a model turn (slash commands, plugins) have no id:
        # derive one that both hooks compute the same way.
        scope = _str(kwargs.get("turn_id")) or _str(kwargs.get("session_id")) or "hermes"
        call_id = _cut(f"{scope}:{tool_name}:{args_sha[:16]}", MAX_ID_BYTES)
    base: dict[str, Any] = {
        **_correlation(kwargs),
        "server": _cut(server, MAX_LABEL_BYTES),
        "tool": _cut(tool, MAX_LABEL_BYTES),
        "call_id": call_id,
    }
    if toolset:
        base["toolset"] = _cut(toolset, MAX_LABEL_BYTES)
    api_request_id = _label(kwargs.get("api_request_id"), MAX_ID_BYTES)
    if api_request_id:
        base["api_request_id"] = api_request_id
    base["via"] = _via(hermes_version)
    return base, args_sha


def tool_call_event(
    kwargs: Mapping[str, Any],
    *,
    toolset: str | None = None,
    hermes_version: str | None = None,
) -> DeclaredEvent:
    """``mcp.call`` from the ``pre_tool_call`` hook."""
    base, args_sha = _tool_base(kwargs, toolset, hermes_version)
    return DeclaredEvent("mcp.call", {**base, "args_sha256": args_sha})


def tool_result_event(
    kwargs: Mapping[str, Any],
    *,
    toolset: str | None = None,
    hermes_version: str | None = None,
) -> DeclaredEvent:
    """``mcp.result`` from the ``post_tool_call`` hook.

    ``status`` is Hermes' own (``ok``, ``error``, ``blocked``, ``cancelled``,
    ``timeout``); a status other than ``ok`` adds ``error`` with Hermes'
    ``error_type``. ``error_message`` is never copied.
    """
    base, args_sha = _tool_base(kwargs, toolset, hermes_version)
    data: dict[str, Any] = {**base, "args_sha256": args_sha}
    result = kwargs.get("result")
    if result is None:
        data["result_missing"] = True
    data["result_sha256"] = _hash(result)
    status = _label(kwargs.get("status"), MAX_CODE_BYTES)
    if status:
        data["status"] = status
    if status and status != "ok":
        data["error"] = _label(kwargs.get("error_type"), MAX_CODE_BYTES) or status
    duration = _count(kwargs.get("duration_ms"))
    if duration is not None:
        data["duration_ms"] = duration
    cancellation = _mapping(kwargs.get("cancellation"))
    for key in ("issuer", "phase"):
        value = _label(cancellation.get(key), MAX_CODE_BYTES)
        if value:
            data[f"cancellation_{key}"] = value
    return DeclaredEvent("mcp.result", data)
