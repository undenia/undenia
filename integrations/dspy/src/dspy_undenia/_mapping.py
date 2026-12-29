# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn finished DSPy calls into declared events.

They read DSPy objects by attribute name only (duck typing), so they can be
tested on recorded calls. See ``design/0032-dspy-connector.md`` for the rules.
"""

from __future__ import annotations

import datetime as _dt
import enum
import math
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any

from undenia.chain import format_time
from undenia.client import content_sha256

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "CallRecord",
    "DeclaredEvent",
    "content_hash",
    "llm_events",
    "to_jsonable",
    "tool_events",
]

DEFAULT_AGENT_ID = "dspy"
LOCAL_SERVER = "dspy:local"
MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
_MAX_DEPTH = 28  # the SDK refuses more than 32 levels
_MAX_SAFE_INT = 2**53 - 1
# How far back an LM's history is searched for the entry of a call: other
# threads can have added theirs in the meantime.
_HISTORY_WINDOW = 64
_CREDENTIALS = frozenset({"api_key", "api_base", "base_url", "extra_headers", "headers"})


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass
class CallRecord:
    """What the callback keeps about one DSPy call until it ends."""

    call_id: str
    trace_id: str = ""
    parent_id: str | None = None
    module: str | None = None
    instance: Any = None
    inputs: Mapping[str, Any] = field(default_factory=dict)
    outputs: Any = None
    error: BaseException | None = None
    started_at: _dt.datetime | None = None
    ended_at: _dt.datetime | None = None


def cut(value: str, limit: int) -> str:
    raw = value.encode("utf-8", "replace")
    if len(raw) <= limit:
        return raw.decode("utf-8")
    return raw[:limit].decode("utf-8", errors="ignore")


def label(value: object, limit: int = MAX_LABEL_BYTES) -> str | None:
    if isinstance(value, str) and value.strip():
        return cut(value.strip(), limit)
    return None


def _mapping(value: object) -> Mapping[Any, Any]:
    return value if isinstance(value, Mapping) else {}


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    return max(0, int(value))


def _type_name(value: object) -> str:
    cls = value if isinstance(value, type) else type(value)
    return f"{cls.__module__}.{cls.__qualname__}"


# -- content, hashed only -----------------------------------------------------------------


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of span content, used only to hash it.

    Pydantic models, dataclasses (the requests and responses of DSPy 3.5) and
    ``dspy.Example`` / ``dspy.Prediction`` give their fields. An object without
    a JSON form is replaced by the name of its class, never by its ``repr``,
    which can hold a memory address: the same content always has the same hash.
    """
    if _depth > _MAX_DEPTH:
        return "<nested too deeply>"
    down = _depth + 1
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, enum.Enum):
        return to_jsonable(value.value, _depth=down)
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, int):
        return value if abs(value) <= _MAX_SAFE_INT else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return content_sha256(bytes(value))
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v, _depth=down) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v, _depth=down) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((to_jsonable(v, _depth=down) for v in value), key=repr)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if not isinstance(value, type):
        converted = _convert(value)
        if converted is not None:
            return to_jsonable(converted, _depth=down)
    return f"<{_type_name(value)}>"


def _convert(value: object) -> object:
    """A plainer form of an object, or None. An odd object must not stop the event."""
    try:
        for method in ("toDict", "model_dump"):
            dump = getattr(value, method, None)
            if callable(dump):
                dumped = dump()
                if isinstance(dumped, Mapping):
                    return dumped
        if is_dataclass(value) and not isinstance(value, type):
            return {f.name: getattr(value, f.name) for f in fields(value)}
    except Exception:
        return None
    return None


def content_hash(value: object) -> str:
    """SHA-256 of content: a string as its UTF-8 bytes, anything else as JCS of its JSON form.

    ``None`` (absent) hashes as empty bytes.
    """
    if value is None:
        return content_sha256(b"")
    plain = to_jsonable(value)
    return content_sha256(plain)


def request_body(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """An LM's inputs, without what is absent and without the connection settings."""
    body: dict[str, Any] = {}
    for key, value in inputs.items():
        if value is None or key in _CREDENTIALS:
            continue
        if key in {"kwargs", "options"} and isinstance(value, Mapping):
            value = {k: v for k, v in value.items() if v is not None and k not in _CREDENTIALS}  # noqa: PLW2901
            if not value:
                continue
        body[str(key)] = value
    return body


# -- events -------------------------------------------------------------------------------


def _common(record: CallRecord, dspy_version: str | None) -> dict[str, Any]:
    data: dict[str, Any] = {"trace_id": record.trace_id or record.call_id}
    if record.parent_id:
        data["parent_span_id"] = record.parent_id
    module = label(record.module)
    if module:
        data["module"] = module
    if record.started_at:
        data["started_at"] = format_time(record.started_at)
    if record.ended_at:
        data["ended_at"] = format_time(record.ended_at)
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "dspy"}
    if dspy_version:
        via["version"] = cut(dspy_version, 64)
    data["via"] = via
    return data


def _status(record: CallRecord, missing: str) -> dict[str, Any]:
    """``ok`` or ``error`` with the exception's class name. Its message can quote content."""
    if record.error is not None:
        return {"status": "error", "error": cut(type(record.error).__name__, 128)}
    return {"status": "ok"} if record.outputs is not None else {"status": "ok", missing: True}


def api_host(url: object) -> str | None:
    """Host (and port) of a URL, never its path, query or credentials."""
    text = str(url).strip() if url is not None else ""
    if not text:
        return None
    try:
        parsed = urllib.parse.urlsplit(text if "//" in text else f"//{text}")
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not host:
        return None
    return f"{host}:{port}" if port else host


def _provider(model: str, host: str | None) -> tuple[str, str]:
    """Provider and model of a DSPy model string (``openai/gpt-5-mini``)."""
    prefix, slash, name = model.partition("/")
    if not slash or not prefix or not name:
        return "unknown", model or "unknown"
    if prefix == "openai" and host and host != "api.openai.com":
        return "openai-compatible", name
    return prefix, name


def _history_entry(record: CallRecord) -> Mapping[Any, Any]:
    """The entry DSPy added to the LM's history for this call, if any."""
    history = getattr(record.instance, "history", None)
    if not isinstance(history, list) or record.outputs is None:
        return {}
    for entry in reversed(history[-_HISTORY_WINDOW:]):
        if isinstance(entry, Mapping) and (
            entry.get("outputs") is record.outputs or entry.get("response") is record.outputs
        ):
            return entry
    return {}


@dataclass(frozen=True)
class _Reply:
    model: str | None = None
    finish_reason: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cached: bool = False


def _reply(record: CallRecord) -> _Reply:
    entry = _history_entry(record)
    response = entry.get("response", record.outputs)
    if isinstance(response, (list, tuple)):  # one response per candidate
        response = response[0] if response else None
    usage = entry.get("usage")
    if not isinstance(usage, Mapping):
        raw = getattr(response, "usage", None)
        usage = {k: getattr(raw, k, None) for k in ("input_tokens", "output_tokens")}
    cached = getattr(response, "cache_hit", None)
    if cached is None:
        # DSPy 3.0 only empties the usage of an answer that comes from its cache.
        cached = bool(entry) and not usage
    finish = getattr(response, "finish_reason", None)
    if finish is None:
        choices = getattr(response, "choices", None)
        if isinstance(choices, (list, tuple)) and choices:
            finish = getattr(choices[0], "finish_reason", None)
    if not isinstance(finish, str) or not finish.isidentifier():
        finish = None
    return _Reply(
        model=label(entry.get("response_model")) or label(getattr(response, "model", None)),
        finish_reason=cut(finish, 64) if finish else None,
        tokens_in=0 if cached else _int(usage.get("prompt_tokens", usage.get("input_tokens"))),
        tokens_out=0
        if cached
        else _int(usage.get("completion_tokens", usage.get("output_tokens"))),
        cached=cached is True,
    )


def llm_events(record: CallRecord, *, dspy_version: str | None = None) -> list[DeclaredEvent]:
    """``llm.request`` and ``llm.response`` of a language model call.

    An answer that DSPy takes from its cache is recorded with ``cached: true``
    and no token: the program used it, no provider was called.
    """
    lm = record.instance
    settings = _mapping(getattr(lm, "kwargs", None))
    host = api_host(settings.get("api_base") or settings.get("base_url"))
    provider, asked = _provider(label(getattr(lm, "model", None)) or "", host)
    reply = _reply(record) if record.error is None else _Reply()
    base: dict[str, Any] = {
        **_common(record, dspy_version),
        "api": label(getattr(lm, "model_type", None)) or "chat",
        "provider": provider,
        "model": reply.model or asked,
        "request_id": record.call_id,
    }
    if host:
        base["api_host"] = cut(host, MAX_LABEL_BYTES)
    if reply.model and reply.model != asked:
        base["requested_model"] = asked
    if reply.cached:
        base["cached"] = True
    request = {
        **base,
        "body_sha256": content_hash(request_body(record.inputs)),
        "tokens_in": reply.tokens_in,
        "tokens_out": 0,
    }
    response = {
        **base,
        "body_sha256": content_hash(record.outputs),
        "tokens_in": reply.tokens_in,
        "tokens_out": reply.tokens_out,
        **_status(record, "response_missing"),
    }
    if reply.finish_reason:
        response["finish_reason"] = reply.finish_reason
    return [DeclaredEvent("llm.request", request), DeclaredEvent("llm.response", response)]


def tool_events(record: CallRecord, *, dspy_version: str | None = None) -> list[DeclaredEvent]:
    """``mcp.call`` and ``mcp.result`` of a tool call.

    The call comes from a ``dspy.Tool``, or from code in a DSPy interpreter
    (``tool_name`` in the inputs). DSPy keeps no address for the tools made
    from an MCP session: their server is ``mcp:unknown``.
    """
    in_code = label(record.inputs.get("tool_name"))
    if in_code:
        arguments: Any = dict(_mapping(record.inputs.get("kwargs")))
        if record.inputs.get("args"):
            arguments = {"args": record.inputs["args"], "kwargs": arguments}
    else:
        arguments = _mapping(record.inputs.get("kwargs"))
    func = getattr(record.instance, "func", None)
    from_mcp = getattr(func, "__module__", None) == "dspy.utils.mcp"
    base = {
        **_common(record, dspy_version),
        "server": "mcp:unknown" if from_mcp else LOCAL_SERVER,
        "tool": in_code or label(getattr(record.instance, "name", None)) or "unknown",
        "tool_type": cut(type(record.instance).__name__, 128),
        "call_id": record.call_id,
        "args_sha256": content_hash(arguments),
    }
    result = {
        **base,
        "result_sha256": content_hash(record.outputs),
        **_status(record, "result_missing"),
    }
    return [DeclaredEvent("mcp.call", base), DeclaredEvent("mcp.result", result)]
