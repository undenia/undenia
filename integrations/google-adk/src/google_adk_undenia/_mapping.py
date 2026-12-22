# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn Google ADK callback arguments into declared events.

They read ADK objects by attribute name only (duck typing), so they work on
ADK 1.x and 2.x alike and can be tested on recorded payloads. See
``design/0015-google-adk-connector.md`` for the rules.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from google.genai import types as genai_types
from undenia.client import content_sha256

__all__ = [
    "DEFAULT_AGENT_FORMAT",
    "LOCAL_SERVER",
    "CallContext",
    "DeclaredEvent",
    "ToolIdentity",
    "content_hash",
    "context_of",
    "error_fields",
    "model_error_event",
    "provider_for",
    "request_event",
    "response_event",
    "to_jsonable",
    "tool_call_event",
    "tool_identity",
    "tool_result_event",
]

LOCAL_SERVER = "google-adk:local"
DEFAULT_AGENT_FORMAT = "{app}/{agent}"
MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
EMPTY = b""

# Labels copied from errors must look like labels. Anything else (a sentence,
# a quoted prompt) is replaced by "error".
_LABEL = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,63}")

# Google API status names (google.rpc.Code), as `APIError.status` carries them.
API_STATUSES = frozenset(
    {
        "OK",
        "CANCELLED",
        "UNKNOWN",
        "INVALID_ARGUMENT",
        "DEADLINE_EXCEEDED",
        "NOT_FOUND",
        "ALREADY_EXISTS",
        "PERMISSION_DENIED",
        "RESOURCE_EXHAUSTED",
        "FAILED_PRECONDITION",
        "ABORTED",
        "OUT_OF_RANGE",
        "UNIMPLEMENTED",
        "INTERNAL",
        "UNAVAILABLE",
        "DATA_LOSS",
        "UNAUTHENTICATED",
    }
)


def _enum_names(name: str) -> frozenset[str]:
    enum = getattr(genai_types, name, None)
    try:
        return frozenset(str(m.name) for m in enum) if enum is not None else frozenset()
    except TypeError:  # pragma: no cover - not an enum in some release
        return frozenset()


# Codes ADK and google-genai write in `LlmResponse.error_code` / `finish_reason`:
# finish reasons, prompt block reasons, API statuses and ADK's own codes. Only
# these are copied; any other value (a model adapter may put free text there)
# is recorded as "other".
KNOWN_CODES = (
    API_STATUSES
    | _enum_names("FinishReason")
    | _enum_names("BlockedReason")
    | {
        "UNKNOWN_ERROR",
        "JSON_PARSE_ERROR",
        "INVOCATION_ABORTED",
        "TTS_SYNTHESIS_FAILED",
        "CASCADE_TURN_FAILED",
        "MODEL_RETURNED_NO_CONTENT",
        "UNDENIA_NOT_RECORDED",
    }
)


def known_code(value: object) -> str | None:
    """A recognised error or finish code (enum member, name or HTTP status), else ``"other"``."""
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value) if 100 <= value <= 599 else "other"
    if isinstance(value, str):
        text = value.strip()
    else:
        name = getattr(value, "name", None)
        text = name.strip() if isinstance(name, str) else ""
    if not text:
        return "other"
    if text in KNOWN_CODES:
        return text
    if text.isdigit() and 100 <= int(text) <= 599:
        return text
    return "other"


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class CallContext:
    """What a callback context tells about where a call happens."""

    app_name: str | None = None
    agent_name: str | None = None
    invocation_id: str | None = None
    session_id: str | None = None
    user_id: str | None = None
    branch: str | None = None
    streaming: str | None = None


@dataclass(frozen=True)
class ToolIdentity:
    """Server, tool name and ADK tool class of a tool."""

    server: str
    tool: str
    tool_type: str
    long_running: bool = False


def cut(value: str, limit: int) -> str:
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
    if text is None:
        return None
    return text if _LABEL.fullmatch(text) else "error"


def _int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and math.isfinite(value):
        return max(0, int(value))
    return 0


def get_member(obj: object, name: str) -> Any:
    """``obj[name]`` for mappings, else ``getattr(obj, name, None)``; never raises."""
    if isinstance(obj, Mapping):
        return obj.get(name)
    try:
        return getattr(obj, name, None)
    except Exception:  # a property that raises is treated as absent
        return None


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of callback content, used only to hash it.

    Pydantic objects (``LlmRequest``, ``LlmResponse``, ``types.Content``) use
    ``model_dump(mode="json", exclude_none=True)``; unknown objects become their
    ``str``. The result is hashed with RFC 8785, so key order does not matter.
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
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v, _depth=_depth + 1) for v in value]
    dump = getattr(value, "model_dump", None)
    dumped: object = None
    if callable(dump):
        try:
            dumped = dump(mode="json", exclude_none=True)
        except Exception:  # an odd object is hashed by its str below
            dumped = None
    if dumped is not None:
        return to_jsonable(dumped, _depth=_depth + 1)
    return str(value)


def content_hash(value: object) -> str:
    """SHA-256 of content: a string as its UTF-8 bytes, anything else as JCS of its JSON form.

    ``None`` (no content) hashes as empty bytes.
    """
    if value is None:
        return content_sha256(EMPTY)
    if isinstance(value, str):
        return content_sha256(value)
    return content_sha256(to_jsonable(value))


def context_of(ctx: object) -> CallContext:
    """Read a ``CallbackContext`` or ``ToolContext`` (any ADK release) into a ``CallContext``."""
    inv = get_member(ctx, "_invocation_context")
    session = get_member(inv, "session") if inv is not None else get_member(ctx, "session")
    run_config = get_member(inv, "run_config") if inv is not None else None
    mode = get_member(run_config, "streaming_mode")
    mode_value = (
        get_member(mode, "value") if mode is not None and not isinstance(mode, str) else mode
    )
    streaming = _str(mode_value)
    if streaming is not None and streaming.lower() in {"none", "streamingmode.none"}:
        streaming = None
    return CallContext(
        app_name=_str(get_member(inv, "app_name")) or _str(get_member(session, "app_name")),
        agent_name=_str(get_member(ctx, "agent_name")),
        invocation_id=_str(get_member(ctx, "invocation_id"))
        or _str(get_member(inv, "invocation_id")),
        session_id=_str(get_member(session, "id")),
        user_id=_str(get_member(inv, "user_id")) or _str(get_member(session, "user_id")),
        branch=_str(get_member(inv, "branch")),
        streaming=_label(streaming) if streaming else None,
    )


def agent_identity(cc: CallContext, fmt: str, default: str) -> tuple[str, str]:
    """``(agent_id, agent_name)`` for a call: the format filled with app and agent names."""
    app = cc.app_name or "adk"
    agent = cc.agent_name or default
    try:
        agent_id = fmt.format(app=app, agent=agent)
    except (KeyError, IndexError, ValueError):
        agent_id = DEFAULT_AGENT_FORMAT.format(app=app, agent=agent)
    agent_id = cut(agent_id or default, MAX_AGENT_ID_BYTES)
    name = cut(f"Google ADK agent {agent} (app {app})", MAX_AGENT_NAME_BYTES)
    return agent_id, name


def common_fields(cc: CallContext, adk_version: str | None) -> dict[str, Any]:
    """Members shared by every event: where the call happened, never what it said."""
    out: dict[str, Any] = {}
    if cc.app_name:
        out["app_name"] = cut(cc.app_name, MAX_LABEL_BYTES)
    if cc.agent_name:
        out["adk_agent"] = cut(cc.agent_name, MAX_LABEL_BYTES)
    if cc.branch:
        out["branch"] = cut(cc.branch, MAX_LABEL_BYTES)
    if cc.invocation_id:
        out["invocation_id"] = cut(cc.invocation_id, MAX_LABEL_BYTES)
    # Session and user ids are chosen by the application and can be personal
    # identifiers (an e-mail address, a phone number): only their hashes leave.
    if cc.session_id:
        out["session_sha256"] = content_sha256(cc.session_id)
    if cc.user_id:
        out["user_sha256"] = content_sha256(cc.user_id)
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "google-adk"}
    if adk_version:
        via["version"] = cut(adk_version, 64)
    out["via"] = via
    return out


def provider_for(model: str | None) -> str:
    """Provider named by an ADK model string, else ``"unknown"``."""
    if not model:
        return "unknown"
    lowered = model.lower()
    if "/" in lowered and not lowered.startswith(("projects/", "models/", "tunedmodels/")):
        # LiteLLM-style names ("openai/gpt-4o", "anthropic/claude-...") name the provider.
        head = lowered.split("/", 1)[0]
        if head:
            return head
    name = lowered.rsplit("/", 1)[-1]
    if name.startswith(("gemini", "gemma", "learnlm", "imagen", "veo")) or lowered.startswith(
        ("projects/", "models/", "tunedmodels/")
    ):
        if os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true", "yes"}:
            return "google-vertex"
        return "google"
    if name.startswith("claude"):
        return "anthropic"
    return "unknown"


def _usage(response: object) -> dict[str, int]:
    usage = get_member(response, "usage_metadata")
    if usage is None:
        return {"tokens_in": 0, "tokens_out": 0}
    out = {
        "tokens_in": _int(get_member(usage, "prompt_token_count")),
        "tokens_out": _int(get_member(usage, "candidates_token_count")),
    }
    for src, dst in (
        ("cached_content_token_count", "cache_read_tokens"),
        ("thoughts_token_count", "reasoning_tokens"),
        ("tool_use_prompt_token_count", "tool_use_prompt_tokens"),
    ):
        value = _int(get_member(usage, src))
        if value:
            out[dst] = value
    return out


def _count_tools(llm_request: object) -> int:
    config = get_member(llm_request, "config")
    count = 0
    for tool in get_member(config, "tools") or []:
        decls = get_member(tool, "function_declarations")
        count += len(decls) if isinstance(decls, list) and decls else 1
    return count


def request_event(
    cc: CallContext,
    llm_request: object,
    *,
    request_id: str,
    adk_version: str | None = None,
) -> DeclaredEvent:
    """``llm.request`` for a ``before_model_callback``."""
    model = _str(get_member(llm_request, "model"))
    contents = get_member(llm_request, "contents")
    data: dict[str, Any] = {
        **common_fields(cc, adk_version),
        "provider": cut(provider_for(model), MAX_LABEL_BYTES),
        "model": cut(model or "unknown", MAX_LABEL_BYTES),
        "request_id": cut(request_id, MAX_LABEL_BYTES),
        "body_sha256": content_hash(llm_request),
        "tokens_in": 0,
        "tokens_out": 0,
        "message_count": len(contents) if isinstance(contents, list) else 0,
        "tool_count": _count_tools(llm_request),
    }
    if cc.streaming:
        data["streaming"] = cc.streaming
    return DeclaredEvent("llm.request", data)


def _model_base(
    cc: CallContext,
    *,
    request_id: str,
    model: str | None,
    adk_version: str | None,
    duration_ms: int | None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        **common_fields(cc, adk_version),
        "provider": cut(provider_for(model), MAX_LABEL_BYTES),
        "model": cut(model or "unknown", MAX_LABEL_BYTES),
        "request_id": cut(request_id, MAX_LABEL_BYTES),
    }
    if cc.streaming:
        data["streaming"] = cc.streaming
    if duration_ms is not None:
        data["duration_ms"] = max(0, int(duration_ms))
    return data


def response_event(
    cc: CallContext,
    llm_response: object,
    *,
    request_id: str,
    model: str | None,
    chunks: int = 0,
    duration_ms: int | None = None,
    adk_version: str | None = None,
) -> DeclaredEvent:
    """``llm.response`` for the final (non-partial) ``after_model_callback`` of a call."""
    data = _model_base(
        cc, request_id=request_id, model=model, adk_version=adk_version, duration_ms=duration_ms
    )
    data["body_sha256"] = content_hash(llm_response)
    data.update(_usage(llm_response))
    finish_label = known_code(get_member(llm_response, "finish_reason"))
    if finish_label:
        data["finish_reason"] = finish_label
    version = _str(get_member(llm_response, "model_version"))
    if version and version != model:
        data["response_model"] = cut(version, MAX_LABEL_BYTES)
    code_label = known_code(get_member(llm_response, "error_code"))
    if code_label:
        # ADK puts the finish reason of a refused answer here ("SAFETY", ...).
        # `error_message` is never copied: it can quote the prompt.
        data["error"] = "model_error"
        data["error_code"] = code_label
    if get_member(llm_response, "interrupted") is True:
        data["interrupted"] = True
    if chunks:
        data["chunks"] = chunks
    content = get_member(llm_response, "content")
    parts = get_member(content, "parts")
    if isinstance(parts, list):
        calls = sum(1 for p in parts if get_member(p, "function_call") is not None)
        if calls:
            data["tool_call_count"] = calls
    return DeclaredEvent("llm.response", data)


def error_fields(error: BaseException | None) -> dict[str, Any]:
    """Labels of an exception: class name, numeric code and status name. Never its message."""
    if error is None:
        return {}
    out: dict[str, Any] = {"error": cut(type(error).__name__, 128)}
    code = get_member(error, "code")
    if isinstance(code, int) and not isinstance(code, bool) and 0 <= code < 1000:
        out["error_code"] = code
    status = get_member(error, "status")
    if isinstance(status, str) and status in API_STATUSES:
        out["error_status"] = status
    if isinstance(error, asyncio.CancelledError):
        out["cancelled"] = True
    return out


def model_error_event(
    cc: CallContext,
    error: BaseException,
    *,
    request_id: str,
    model: str | None,
    duration_ms: int | None = None,
    chunks: int = 0,
    adk_version: str | None = None,
) -> DeclaredEvent:
    """``llm.response`` with ``error`` for an ``on_model_error_callback``."""
    data = _model_base(
        cc, request_id=request_id, model=model, adk_version=adk_version, duration_ms=duration_ms
    )
    data["body_sha256"] = content_sha256(EMPTY)
    data["tokens_in"] = 0
    data["tokens_out"] = 0
    if chunks:
        data["chunks"] = chunks
    data.update(error_fields(error))
    return DeclaredEvent("llm.response", data)


def api_host(url: object) -> str | None:
    """Host (and port) of a URL, never its path, query or credentials."""
    text = _str(url) if isinstance(url, str) else None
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


def _mcp_server(tool: object) -> str | None:
    manager = get_member(tool, "_mcp_session_manager")
    params = get_member(manager, "_connection_params") if manager is not None else None
    if params is None:
        return None
    host = api_host(get_member(params, "url"))
    if host:
        return f"mcp:{host}"
    server_params = get_member(params, "server_params") or params
    command = _str(get_member(server_params, "command"))
    if command:
        # The command's file name only: its directory and arguments can hold
        # user names, paths and tokens.
        return f"mcp:stdio:{os.path.basename(command.replace(chr(92), '/'))}"
    return "mcp:unknown"


def tool_identity(tool: object) -> ToolIdentity:
    """Server, name and class of an ADK tool.

    MCP tools (``McpTool``) get ``mcp:<host[:port]>`` for HTTP/SSE servers and
    ``mcp:stdio:<command file name>`` for local ones; every other tool
    (function tools, agent tools, OpenAPI tools, ...) gets ``google-adk:local``.
    """
    name = _str(get_member(tool, "name")) or "unknown"
    tool_type = type(tool).__name__ if not isinstance(tool, Mapping) else "unknown"
    server = _mcp_server(tool) or LOCAL_SERVER
    return ToolIdentity(
        server=cut(server, MAX_LABEL_BYTES),
        tool=cut(name, MAX_LABEL_BYTES),
        tool_type=cut(tool_type, 128),
        long_running=get_member(tool, "is_long_running") is True,
    )


def tool_call_event(
    cc: CallContext,
    identity: ToolIdentity,
    args: object,
    *,
    call_id: str,
    adk_version: str | None = None,
) -> DeclaredEvent:
    """``mcp.call`` for a ``before_tool_callback``."""
    data: dict[str, Any] = {
        **common_fields(cc, adk_version),
        "server": identity.server,
        "tool": identity.tool,
        "tool_type": identity.tool_type,
        "call_id": cut(call_id, MAX_LABEL_BYTES),
        "args_sha256": content_hash(args),
    }
    if identity.long_running:
        data["long_running"] = True
    return DeclaredEvent("mcp.call", data)


def tool_result_event(
    cc: CallContext,
    identity: ToolIdentity,
    *,
    call_id: str,
    args_sha256: str,
    result: object,
    status: str,
    error: BaseException | None = None,
    duration_ms: int | None = None,
    adk_version: str | None = None,
) -> DeclaredEvent:
    """``mcp.result`` for an ``after_tool_callback`` or an ``on_tool_error_callback``."""
    data: dict[str, Any] = {
        **common_fields(cc, adk_version),
        "server": identity.server,
        "tool": identity.tool,
        "tool_type": identity.tool_type,
        "call_id": cut(call_id, MAX_LABEL_BYTES),
        "args_sha256": args_sha256,
        "result_sha256": content_hash(result),
        "status": status,
    }
    if result is None and status == "ok":
        data["result_missing"] = True
    if duration_ms is not None:
        data["duration_ms"] = max(0, int(duration_ms))
    data.update(error_fields(error))
    return DeclaredEvent("mcp.result", data)
