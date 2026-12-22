# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn finished OpenAI Agents SDK spans into declared events.

The functions read span data by attribute name only (duck typing), so they
can be tested on recorded spans. See ``design/0006-openai-agents-connector.md``
for the rules.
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
    "SpanInfo",
    "build_events",
    "guardrail_approval",
    "llm_request_before",
    "response_only",
    "to_jsonable",
    "tool_call_before",
]

DEFAULT_AGENT_ID = "openai-agents"
LOCAL_SERVER = "openai-agents:local"
MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
EMPTY = b""

# Error messages the SDK itself writes in `SpanError.message`. They never
# quote user content. Any other message (custom spans, future SDK versions,
# messages built from an exception) is recorded as "error".
KNOWN_ERRORS = frozenset(
    {
        "Error getting response",
        "Error streaming response",
        "Error running tool",
        "Error running tool (non-fatal)",
        "Invalid JSON provided",
        "Invalid JSON input for tool",
        "Function span cancelled",
        "Tool execution cancelled",
        "Tool not found",
        "Custom tool not found",
        "Computer tool not found",
        "Shell tool not found",
        "Local shell tool not found",
        "Local shell executor not found",
        "Apply patch tool not found",
        "MCP server label not found",
        "Handoff invocation failed",
        "Multiple handoffs requested",
        "Invalid tool call",
        "Invalid input filter",
        "Invalid input filter result",
        "Error in call_model_input_filter",
        "Guardrail tripwire triggered",
        "Max turns exceeded",
        "Model timeout",
        "Error",
    }
)


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class SpanInfo:
    """What the processor knows about a span beyond its data."""

    trace_id: str
    span_id: str
    parent_id: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    error: Mapping[str, Any] | None = None
    workflow: str | None = None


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


def _int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and math.isfinite(value):
        return max(0, int(value))
    return 0


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of span content, used only to hash it.

    Pydantic objects (``Response``, output items) use
    ``model_dump(mode="json")``; unknown objects become their ``str``. The
    result is hashed with RFC 8785, so key order does not matter.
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


def content_hash(value: object) -> str:
    """SHA-256 of content: a string as its UTF-8 bytes, anything else as JCS of its JSON form.

    ``None`` (content withheld or absent) hashes as empty bytes.
    """
    if value is None:
        return content_sha256(EMPTY)
    if isinstance(value, str):
        return content_sha256(value)
    return content_sha256(to_jsonable(value))


def _time(value: object) -> str | None:
    text = _str(value)
    if text is None:
        return None
    try:
        when = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=_dt.UTC)
    return format_time(when)


def api_host(base_url: object) -> str | None:
    """Host (and port) of a base URL, never its path, query or credentials."""
    text = _str(str(base_url)) if base_url is not None else None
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


def provider_for(host: str | None, model: str | None, default: str) -> str:
    if host:
        if host == "api.openai.com":
            return "openai"
        if host.endswith(".openai.azure.com"):
            return "azure-openai"
        return "openai-compatible"
    if model and "/" in model:
        # LiteLLM-style model names ("anthropic/claude-...") name the provider.
        head = model.split("/", 1)[0]
        if head:
            return head
    return default


def error_fields(error: Mapping[str, Any] | None) -> dict[str, Any]:
    if not error:
        return {}
    message = _str(_mapping(error).get("message"))
    return {"error": message if message in KNOWN_ERRORS else "error"}


def _common(info: SpanInfo, sdk_version: str | None) -> dict[str, Any]:
    extra: dict[str, Any] = {
        "trace_id": cut(info.trace_id, MAX_LABEL_BYTES),
        "span_id": cut(info.span_id, MAX_LABEL_BYTES),
    }
    if info.parent_id:
        extra["parent_span_id"] = cut(info.parent_id, MAX_LABEL_BYTES)
    workflow = _str(info.workflow)
    if workflow:
        extra["workflow"] = cut(workflow, MAX_LABEL_BYTES)
    started = _time(info.started_at)
    ended = _time(info.ended_at)
    if started:
        extra["started_at"] = started
    if ended:
        extra["ended_at"] = ended
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "openai-agents"}
    if sdk_version:
        via["version"] = cut(sdk_version, 64)
    extra["via"] = via
    return extra


def _usage(usage: object) -> tuple[int, int]:
    u = _mapping(usage)
    return _int(u.get("input_tokens")), _int(u.get("output_tokens"))


def _llm_pair(
    base: dict[str, Any],
    request_body: object,
    response_body: object,
    usage: object,
    *,
    failed: bool,
) -> list[DeclaredEvent]:
    tokens_in, tokens_out = _usage(usage)
    # The SDK withholds both sides together (`trace_include_sensitive_data=False`).
    # A missing response next to a recorded request means the call produced
    # none: a failure that older SDKs do not mark on the span.
    request_withheld = request_body is None
    request_extra: dict[str, Any] = {"content_withheld": True} if request_withheld else {}
    response_extra: dict[str, Any] = {}
    if response_body is None and not failed:
        response_extra = (
            {"content_withheld": True} if request_withheld else {"response_missing": True}
        )
    return [
        DeclaredEvent(
            "llm.request",
            {
                **base,
                **request_extra,
                "body_sha256": content_hash(request_body),
                "tokens_in": tokens_in,
                "tokens_out": 0,
            },
        ),
        DeclaredEvent(
            "llm.response",
            {
                **base,
                **response_extra,
                "body_sha256": content_hash(response_body),
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
            },
        ),
    ]


def _tool_pair(
    base: dict[str, Any], args: object, result: object, *, withheld: bool, failed: bool
) -> list[DeclaredEvent]:
    args_sha = content_hash(args)
    marker: dict[str, Any] = {"content_withheld": True} if withheld else {}
    result_extra: dict[str, Any] = dict(marker)
    if result is None and not withheld and not failed:
        result_extra["result_missing"] = True
    return [
        DeclaredEvent("mcp.call", {**base, **marker, "args_sha256": args_sha}),
        DeclaredEvent(
            "mcp.result",
            {
                **base,
                **result_extra,
                "args_sha256": args_sha,
                "result_sha256": content_hash(result),
            },
        ),
    ]


def build_events(
    span_data: object, info: SpanInfo, *, sdk_version: str | None = None
) -> list[DeclaredEvent]:
    """Map one finished span to its declared events (none for spans that are not calls).

    Only the members listed in the design document are copied; inputs,
    outputs, arguments and results are reduced to their SHA-256. A span whose
    content the SDK withheld (``trace_include_sensitive_data=False``) gets
    ``content_withheld: true`` and the hash of empty bytes.
    """
    kind = getattr(span_data, "type", None)
    extra = _common(info, sdk_version)
    error = error_fields(info.error)
    failed = bool(error)

    if kind == "generation":
        config = _mapping(getattr(span_data, "model_config", None))
        host = api_host(config.get("base_url"))
        model = _str(getattr(span_data, "model", None))
        if host:
            extra["api_host"] = cut(host, MAX_LABEL_BYTES)
        base = {
            **extra,
            "api": "chat_completions",
            "provider": cut(provider_for(host, model, "unknown"), MAX_LABEL_BYTES),
            "model": cut(model or "unknown", MAX_LABEL_BYTES),
            "request_id": extra["span_id"],
        }
        request = getattr(span_data, "input", None)
        response = getattr(span_data, "output", None)
        events = _llm_pair(
            base,
            request,
            None if failed else response,
            getattr(span_data, "usage", None),
            failed=failed,
        )
        events[1].data.update(error)
        return events

    if kind == "response":
        response = getattr(span_data, "response", None)
        request = getattr(span_data, "input", None)
        model = _str(getattr(response, "model", None))
        response_id = _str(getattr(response, "id", None)) or _str(
            getattr(span_data, "_response_id", None)
        )
        base = {
            **extra,
            "api": "responses",
            "provider": "openai",
            "model": cut(model or "unknown", MAX_LABEL_BYTES),
            "request_id": extra["span_id"],
        }
        if response_id:
            base["response_id"] = cut(response_id, MAX_LABEL_BYTES)
        events = _llm_pair(
            base,
            request,
            None if failed else response,
            getattr(span_data, "usage", None),
            failed=failed,
        )
        events[1].data.update(error)
        return events

    if kind in {"transcription", "speech"}:
        model = _str(getattr(span_data, "model", None))
        config = _mapping(getattr(span_data, "model_config", None))
        host = api_host(config.get("base_url"))
        if host:
            extra["api_host"] = cut(host, MAX_LABEL_BYTES)
        base = {
            **extra,
            "api": kind,
            "provider": cut(provider_for(host, model, "openai"), MAX_LABEL_BYTES),
            "model": cut(model or "unknown", MAX_LABEL_BYTES),
            "request_id": extra["span_id"],
        }
        request = getattr(span_data, "input", None)
        response = getattr(span_data, "output", None)
        events = _llm_pair(
            base,
            request,
            None if failed else response,
            None,
            failed=failed,
        )
        events[1].data.update(error)
        return events

    if kind == "function":
        mcp = _mapping(getattr(span_data, "mcp_data", None))
        server = _str(mcp.get("server")) or LOCAL_SERVER
        tool = _str(getattr(span_data, "name", None)) or "unknown"
        base = {
            **extra,
            "server": cut(server, MAX_LABEL_BYTES),
            "tool": cut(tool, MAX_LABEL_BYTES),
            "call_id": extra["span_id"],
        }
        args = getattr(span_data, "input", None)
        result = getattr(span_data, "output", None)
        events = _tool_pair(base, args, result, withheld=args is None, failed=failed)
        events[1].data.update(error)
        return events

    if kind == "mcp_tools":
        server = _str(getattr(span_data, "server", None)) or "unknown"
        result = getattr(span_data, "result", None)
        base = {
            **extra,
            "server": cut(server, MAX_LABEL_BYTES),
            "tool": "tools/list",
            "call_id": extra["span_id"],
        }
        # Listing takes no arguments: the call hashes an empty object.
        events = _tool_pair(base, {}, result, withheld=False, failed=failed)
        events[1].data.update(error)
        return events

    return []


def guardrail_approval(
    span_data: object, info: SpanInfo, *, sdk_version: str | None = None
) -> DeclaredEvent | None:
    """An ``approval.decided`` with decision ``denied`` for a guardrail whose tripwire fired."""
    if getattr(span_data, "type", None) != "guardrail":
        return None
    if getattr(span_data, "triggered", False) is not True:
        return None
    name = cut(_str(getattr(span_data, "name", None)) or "unknown", MAX_LABEL_BYTES)
    return DeclaredEvent(
        "approval.decided",
        {
            **_common(info, sdk_version),
            "request_id": cut(info.span_id, MAX_LABEL_BYTES),
            "action": "guardrail",
            "approver": cut(f"guardrail:{name}", MAX_LABEL_BYTES),
            "decision": "denied",
            "guardrail": name,
            "automated": True,
        },
    )


# -- strict mode: the request half, declared before the call runs -------------------------


def _before_common(
    trace_id: str | None,
    parent_id: str | None,
    workflow: str | None,
    sdk_version: str | None,
    started_at: _dt.datetime | None,
) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if trace_id:
        extra["trace_id"] = cut(trace_id, MAX_LABEL_BYTES)
    if parent_id:
        extra["parent_span_id"] = cut(parent_id, MAX_LABEL_BYTES)
    name = _str(workflow)
    if name:
        extra["workflow"] = cut(name, MAX_LABEL_BYTES)
    when = started_at or _dt.datetime.now(_dt.UTC)
    extra["started_at"] = format_time(when.astimezone(_dt.UTC))
    via: dict[str, Any] = {"name": "openai-agents"}
    if sdk_version:
        via["version"] = cut(sdk_version, 64)
    extra["via"] = via
    extra["declared_before_call"] = True
    return extra


def llm_request_before(
    *,
    request_id: str,
    model: object,
    instructions: object,
    input_items: object,
    trace_id: str | None = None,
    parent_id: str | None = None,
    workflow: str | None = None,
    sdk_version: str | None = None,
    started_at: _dt.datetime | None = None,
) -> DeclaredEvent:
    """The ``llm.request`` that strict mode declares before a model call runs.

    ``model`` is the agent's model: a name, or an SDK ``Model`` object (its
    name, API and provider host are read from it). The body hash covers the
    system prompt and the input items the run hands to the model.
    """
    name = _str(model) or _str(getattr(model, "model", None))
    client = getattr(model, "_client", None)
    host = api_host(getattr(client, "base_url", None)) if client is not None else None
    data: dict[str, Any] = _before_common(trace_id, parent_id, workflow, sdk_version, started_at)
    kind = type(model).__name__
    if kind == "OpenAIResponsesModel":
        data["api"] = "responses"
    elif kind == "OpenAIChatCompletionsModel":
        data["api"] = "chat_completions"
    if host:
        data["api_host"] = cut(host, MAX_LABEL_BYTES)
    default = "openai" if data.get("api") == "responses" else "unknown"
    data.update(
        {
            "provider": cut(provider_for(host, name, default), MAX_LABEL_BYTES),
            "model": cut(name or "unknown", MAX_LABEL_BYTES),
            "request_id": cut(request_id, MAX_LABEL_BYTES),
            "body_sha256": content_hash({"instructions": instructions, "input": input_items}),
            "tokens_in": 0,
            "tokens_out": 0,
        }
    )
    return DeclaredEvent("llm.request", data)


def tool_call_before(
    *,
    call_id: str,
    tool: str,
    server: str | None,
    arguments: object,
    trace_id: str | None = None,
    parent_id: str | None = None,
    workflow: str | None = None,
    sdk_version: str | None = None,
    started_at: _dt.datetime | None = None,
) -> DeclaredEvent:
    """The ``mcp.call`` that strict mode declares before a tool runs.

    ``call_id`` is the id of the tool's function span when known, so that the
    result the processor declares at span end carries the same id.
    """
    data = _before_common(trace_id, parent_id, workflow, sdk_version, started_at)
    data.update(
        {
            "server": cut(_str(server) or LOCAL_SERVER, MAX_LABEL_BYTES),
            "tool": cut(_str(tool) or "unknown", MAX_LABEL_BYTES),
            "call_id": cut(call_id, MAX_LABEL_BYTES),
            "args_sha256": content_hash(arguments),
        }
    )
    return DeclaredEvent("mcp.call", data)


def response_only(events: list[DeclaredEvent], token: str) -> list[DeclaredEvent]:
    """The response half of a call whose request half strict mode already declared.

    The response takes the declared request's id (``request_id`` or
    ``call_id``). For model calls, ``request_body_sha256`` is the hash of
    what the model actually received, as the span recorded it.
    """
    request, response = events
    data = response.data
    key = "request_id" if request.kind == "llm.request" else "call_id"
    data[key] = cut(token, MAX_LABEL_BYTES)
    if key == "request_id" and not request.data.get("content_withheld"):
        data["request_body_sha256"] = request.data["body_sha256"]
    data["declared_before_call"] = True
    return [response]
