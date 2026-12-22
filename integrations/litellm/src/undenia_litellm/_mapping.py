# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn a LiteLLM logging payload into declared events.

Nothing here imports LiteLLM, so the mapping can be tested on recorded
payloads. See ``design/0001-litellm-connector.md`` for the rules.
"""

from __future__ import annotations

import datetime as _dt
import math
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from undenia.chain import format_time
from undenia.client import content_sha256

__all__ = [
    "AGENT_SOURCES",
    "DEFAULT_AGENT_ID",
    "DEFAULT_AGENT_SOURCES",
    "DeclaredEvent",
    "build_events",
    "resolve_agent",
    "to_jsonable",
]

DEFAULT_AGENT_ID = "litellm"
DEFAULT_AGENT_SOURCES: tuple[str, ...] = ("key_alias", "team_alias", "user_id", "end_user")
AGENT_SOURCES = frozenset(
    {
        "key_alias",
        "team_alias",
        "team_id",
        "user_id",
        "end_user",
        "key_hash",
        "request_metadata",
    }
)

# Placeholder that LiteLLM puts in `user_api_key_user_id` for the master key.
PLACEHOLDER_IDS = frozenset({"default_user_id"})

MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
MCP_CALL_TYPES = frozenset({"call_mcp_tool"})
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


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and math.isfinite(value):
        return max(0, int(value))
    return 0


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of a LiteLLM request or response, used only to hash it.

    Pydantic objects use ``model_dump(mode="json")``; unknown objects become
    their ``str``. The result is hashed with RFC 8785, so key order does not
    matter.
    """
    if _depth > 48:
        return "<nested too deeply>"
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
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


def _time(value: object) -> str | None:
    if isinstance(value, _dt.datetime):
        when = value if value.tzinfo else value.replace(tzinfo=_dt.timezone.utc)
        return format_time(when)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        try:
            return format_time(_dt.datetime.fromtimestamp(float(value), _dt.timezone.utc))
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _host(api_base: object) -> str | None:
    text = _str(api_base)
    if text is None:
        return None
    try:
        parsed = urllib.parse.urlsplit(text if "//" in text else f"//{text}")
        host = parsed.hostname
    except ValueError:
        return None
    if not host:
        return None
    return f"{host}:{parsed.port}" if parsed.port else host


def resolve_agent(
    payload: Mapping[str, Any],
    kwargs: Mapping[str, Any],
    sources: Sequence[str] = DEFAULT_AGENT_SOURCES,
    default: str = DEFAULT_AGENT_ID,
) -> tuple[str, str]:
    """Return ``(agent_id, agent_name)`` for a call, from the first source that has a value."""
    meta = _mapping(payload.get("metadata"))
    key_alias = _str(meta.get("user_api_key_alias"))
    for source in sources:
        value: str | None = None
        if source == "key_alias":
            value = key_alias
        elif source == "team_alias":
            value = _str(meta.get("user_api_key_team_alias"))
        elif source == "team_id":
            value = _str(meta.get("user_api_key_team_id"))
        elif source == "user_id":
            value = _str(meta.get("user_api_key_user_id"))
            if value in PLACEHOLDER_IDS:
                value = None
        elif source == "end_user":
            value = _str(payload.get("end_user")) or _str(meta.get("user_api_key_end_user_id"))
        elif source == "key_hash":
            value = _str(meta.get("user_api_key_hash"))
        elif source == "request_metadata":
            requester = _mapping(meta.get("requester_metadata"))
            call_meta = _mapping(_mapping(kwargs.get("litellm_params")).get("metadata"))
            value = _str(requester.get("undenia_agent_id")) or _str(
                call_meta.get("undenia_agent_id")
            )
        if value:
            name = key_alias if source != "key_hash" and key_alias else value
            return _cut(value, MAX_AGENT_ID_BYTES), _cut(name, MAX_AGENT_NAME_BYTES)
    return _cut(default, MAX_AGENT_ID_BYTES), _cut(default, MAX_AGENT_NAME_BYTES)


def _request_body(payload: Mapping[str, Any], kwargs: Mapping[str, Any]) -> object:
    # LiteLLM also fills `messages` for embeddings, text completions and the
    # Responses API, from `input` or `prompt`: those come first when present.
    for key in ("input", "prompt", "messages"):
        if kwargs.get(key) is not None:
            return kwargs[key]
    return payload.get("messages")


def _response_body(payload: Mapping[str, Any], response_obj: object, failed: bool) -> object:
    if failed:
        return None
    if response_obj is not None:
        return response_obj
    return payload.get("response")


def call_id(payload: Mapping[str, Any], kwargs: Mapping[str, Any]) -> str:
    """LiteLLM's own id of the call, unique per call.

    The payload ``id`` is often the provider's response id, which a provider
    or a cache can repeat, so it comes last.
    """
    for value in (
        payload.get("litellm_call_id"),
        kwargs.get("litellm_call_id"),
        payload.get("id"),
    ):
        text = _str(value)
        if text:
            return _cut(text, 256)
    return ""


def _error(payload: Mapping[str, Any], exception: object) -> dict[str, Any]:
    info = _mapping(payload.get("error_information"))
    name = _str(info.get("error_class"))
    if name is None and isinstance(exception, BaseException):
        name = type(exception).__name__
    out: dict[str, Any] = {"error": _cut(name or "Error", MAX_LABEL_BYTES)}
    code = info.get("error_code")
    if isinstance(code, (str, int)) and not isinstance(code, bool) and str(code):
        out["error_code"] = _cut(str(code), 32)
    return out


def _common(payload: Mapping[str, Any], litellm_version: str | None) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    call_type = _str(payload.get("call_type"))
    if call_type:
        extra["call_type"] = _cut(call_type, MAX_LABEL_BYTES)
    trace_id = _str(payload.get("trace_id"))
    if trace_id:
        extra["trace_id"] = _cut(trace_id, MAX_LABEL_BYTES)
    model_group = _str(payload.get("model_group"))
    if model_group:
        extra["model_group"] = _cut(model_group, MAX_LABEL_BYTES)
    for key in ("stream", "cache_hit"):
        if isinstance(payload.get(key), bool):
            extra[key] = payload[key]
    host = _host(payload.get("api_base"))
    if host:
        extra["api_host"] = _cut(host, MAX_LABEL_BYTES)
    started = _time(payload.get("startTime"))
    ended = _time(payload.get("endTime"))
    if started:
        extra["started_at"] = started
    if ended:
        extra["ended_at"] = ended
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "litellm"}
    if litellm_version:
        via["version"] = _cut(litellm_version, 64)
    extra["via"] = via
    return extra


def _is_mcp(payload: Mapping[str, Any]) -> bool:
    if payload.get("call_type") in MCP_CALL_TYPES:
        return True
    return bool(_mapping(payload.get("metadata")).get("mcp_tool_call_metadata"))


def _mcp_server(meta: Mapping[str, Any]) -> str:
    server = _str(meta.get("mcp_server_name"))
    if server:
        return server
    namespaced = _str(meta.get("namespaced_tool_name"))
    if namespaced:
        for sep in ("/", "-"):
            if sep in namespaced:
                head = namespaced.split(sep, 1)[0]
                if head:
                    return head
    return "unknown"


def build_events(
    payload: Mapping[str, Any],
    kwargs: Mapping[str, Any] | None = None,
    response_obj: object = None,
    *,
    failed: bool = False,
    exception: object = None,
    litellm_version: str | None = None,
) -> list[DeclaredEvent]:
    """Map one finished LiteLLM call to its two declared events.

    ``payload`` is ``kwargs["standard_logging_object"]``. Only the members
    listed in the design document are copied; bodies, arguments and results
    are reduced to their SHA-256.
    """
    kwargs = kwargs or {}
    the_id = call_id(payload, kwargs)
    extra = _common(payload, litellm_version)
    response_id = _str(payload.get("id"))
    if response_id and response_id != the_id:
        extra["response_id"] = _cut(response_id, 256)
    error = _error(payload, exception) if failed else {}

    if _is_mcp(payload):
        meta = _mapping(_mapping(payload.get("metadata")).get("mcp_tool_call_metadata"))
        server = _cut(_mcp_server(meta), MAX_LABEL_BYTES)
        tool = _cut(_str(meta.get("name")) or "unknown", MAX_LABEL_BYTES)
        args_sha = _hash(meta.get("arguments", {}))
        result = meta.get("result")
        result_extra: dict[str, Any] = {}
        if result is None:
            result_extra["result_missing"] = True
            result_sha = content_sha256(EMPTY)
        else:
            result_sha = _hash(result)
        call = {**extra, "server": server, "tool": tool, "call_id": the_id}
        return [
            DeclaredEvent("mcp.call", {**call, "args_sha256": args_sha}),
            DeclaredEvent(
                "mcp.result",
                {
                    **call,
                    **result_extra,
                    **error,
                    "args_sha256": args_sha,
                    "result_sha256": result_sha,
                },
            ),
        ]

    params = _mapping(kwargs.get("litellm_params"))
    provider = (
        _str(payload.get("custom_llm_provider"))
        or _str(params.get("custom_llm_provider"))
        or _str(kwargs.get("custom_llm_provider"))
        or "unknown"
    )
    model = _str(payload.get("model")) or _str(kwargs.get("model")) or "unknown"
    tokens_in = _int(payload.get("prompt_tokens"))
    tokens_out = 0 if failed else _int(payload.get("completion_tokens"))
    base = {
        **extra,
        "provider": _cut(provider, MAX_LABEL_BYTES),
        "model": _cut(model, MAX_LABEL_BYTES),
        "request_id": the_id,
    }
    return [
        DeclaredEvent(
            "llm.request",
            {
                **base,
                "body_sha256": _hash(_request_body(payload, kwargs)),
                "tokens_in": tokens_in,
                "tokens_out": 0,
            },
        ),
        DeclaredEvent(
            "llm.response",
            {
                **base,
                **error,
                "body_sha256": _hash(_response_body(payload, response_obj, failed)),
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
            },
        ),
    ]
