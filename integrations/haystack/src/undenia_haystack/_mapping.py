# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn finished Haystack spans into declared events.

They read Haystack objects by attribute name only (duck typing), so they can
be tested on recorded spans. See ``design/0031-haystack-connector.md`` for the
rules.
"""

from __future__ import annotations

import datetime as _dt
import enum
import math
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any

from undenia.chain import format_time
from undenia.client import content_sha256

__all__ = [
    "DEFAULT_AGENT_ID",
    "LOCAL_SERVER",
    "DeclaredEvent",
    "SpanRecord",
    "ToolIdentity",
    "approval_event",
    "content_hash",
    "llm_events",
    "span_kind",
    "to_jsonable",
    "tool_events",
    "tool_identity",
]

DEFAULT_AGENT_ID = "haystack"
LOCAL_SERVER = "haystack:local"
MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
_MAX_DEPTH = 28  # the SDK refuses more than 32 levels
_MAX_SAFE_INT = 2**53 - 1

LLM = "llm"
TOOL = "tool"
TOOL_INVOKER = "tool_invoker"
APPROVAL = "approval"

_LLM_OPERATIONS = frozenset({"haystack.agent.step.llm", "haystack.chat_generator.run"})
_COMPONENT_RUN = "haystack.component.run"
_TOOL_STEP = "haystack.agent.step.tool"
_CONFIRMATION = "haystack.agent.hook.human_in_the_loop.strategy"
_PROMPT_INPUTS = frozenset({"messages", "prompt", "parts"})
# How `ToolInvocationError` starts. Haystack 3.0 to 3.3 mark a failed tool
# call only by the text of its output, which is compared here, never copied.
_TOOL_FAILURE_PREFIX = "Failed to invoke "

# Generators whose class name says which service they call. The span does not
# hold the address, so any other generator is recorded as "unknown".
_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("AzureOpenAI", "azure-openai"),
    ("OpenAI", "openai"),
    ("OpenRouter", "openrouter"),
    ("Anthropic", "anthropic"),
    ("AmazonBedrock", "amazon-bedrock"),
    ("GoogleGenAI", "google"),
    ("Mistral", "mistral"),
    ("Cohere", "cohere"),
    ("Ollama", "ollama"),
    ("HuggingFace", "huggingface"),
    ("Nvidia", "nvidia"),
    ("TogetherAI", "together"),
    ("Watsonx", "watsonx"),
    ("LlamaCpp", "llama-cpp"),
    ("Mock", "mock"),
)


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class ToolIdentity:
    """Where a tool runs (``server``) and the class that implements it."""

    server: str = LOCAL_SERVER
    tool_type: str | None = None


@dataclass
class SpanRecord:
    """What the tracer keeps about one Haystack span until it ends."""

    operation: str
    tags: dict[str, Any] = field(default_factory=dict)
    trace_id: str = ""
    span_id: str = ""
    parent_id: str | None = None
    pipeline: str | None = None
    component: str | None = None
    started_at: _dt.datetime | None = None
    ended_at: _dt.datetime | None = None
    input: Any = None
    output: Any = None
    has_input: bool = False
    has_output: bool = False
    error: BaseException | None = None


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

    Haystack objects (``ChatMessage``, ``Document``, ``ToolCall``) use their
    own ``to_dict()``, tools their ``tool_spec`` (what the model is told).
    An object without a JSON form is replaced by the name of its class, never
    by its ``repr``, which can hold a memory address: the same content always
    has the same hash.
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
        spec = getattr(value, "tool_spec", None)
        if isinstance(spec, Mapping):
            return spec
        if hasattr(value, "get_selectable_tools") or type(value).__name__.endswith("Toolset"):
            return list(value) if isinstance(value, Iterable) else None
        for method in ("to_dict", "model_dump"):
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


def request_body(inputs: object) -> dict[str, Any]:
    """The part of a generator's inputs that is content: callbacks are left out."""
    return {
        str(k): v for k, v in _mapping(inputs).items() if v is not None and not _is_callback(k, v)
    }


def _is_callback(key: object, value: object) -> bool:
    return key == "streaming_callback" or (callable(value) and not isinstance(value, type))


# -- which spans are calls ----------------------------------------------------------------


def span_kind(operation: str, tags: Mapping[str, Any]) -> str | None:
    """What a span is for Undenia, or None when it is not a call."""
    if operation in _LLM_OPERATIONS:
        return LLM
    if operation == _TOOL_STEP:
        return TOOL
    if operation == _CONFIRMATION:
        return APPROVAL
    if operation != _COMPONENT_RUN:
        return None
    outputs = _mapping(tags.get("haystack.component.output_spec"))
    inputs = _mapping(tags.get("haystack.component.input_spec"))
    if "tool_messages" in outputs and "messages" in inputs:
        return TOOL_INVOKER
    # Haystack has no base class for generators. Its convention is their
    # sockets: a prompt or messages in, replies (or images) out.
    if ("replies" in outputs or "images" in outputs) and _PROMPT_INPUTS & set(inputs):
        return LLM
    return None


def _api(record: SpanRecord) -> str:
    outputs = _mapping(record.tags.get("haystack.component.output_spec"))
    inputs = _mapping(record.tags.get("haystack.component.input_spec"))
    if "images" in outputs:
        return "images"
    if inputs and "messages" not in inputs:
        return "completions"
    return "chat"


def provider_of(component_type: str | None) -> str:
    for prefix, name in _PROVIDERS:
        if component_type and component_type.startswith(prefix):
            return name
    return "unknown"


# -- events -------------------------------------------------------------------------------


def _common(record: SpanRecord, haystack_version: str | None) -> dict[str, Any]:
    data: dict[str, Any] = {"trace_id": record.trace_id, "span_id": record.span_id}
    if record.parent_id:
        data["parent_span_id"] = record.parent_id
    for key, value in (("pipeline", record.pipeline), ("component", record.component)):
        text = label(value)
        if text:
            data[key] = text
    if record.started_at:
        data["started_at"] = format_time(record.started_at)
    if record.ended_at:
        data["ended_at"] = format_time(record.ended_at)
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "haystack"}
    if haystack_version:
        via["version"] = cut(haystack_version, 64)
    data["via"] = via
    return data


def error_name(error: BaseException | None) -> str | None:
    """Class name of an exception. Its message can quote content: never recorded.

    A pipeline wraps what a component raises in ``PipelineRuntimeError``: the
    name is then that of the wrapped exception.
    """
    if error is None:
        return None
    while type(error).__name__ == "PipelineRuntimeError" and error.__cause__ is not None:
        error = error.__cause__
    return cut(type(error).__name__, 128)


def _reply_meta(output: object) -> Mapping[Any, Any]:
    """Metadata of the first reply: ``ChatMessage.meta``, or the ``meta`` output of older ones."""
    out = _mapping(output)
    replies = out.get("replies")
    if isinstance(replies, (list, tuple)) and replies:
        meta = getattr(replies[0], "meta", None)
        if isinstance(meta, Mapping):
            return meta
    metas = out.get("meta")
    if isinstance(metas, (list, tuple)) and metas:
        return _mapping(metas[0])
    return _mapping(metas)


def _usage(meta: Mapping[Any, Any]) -> tuple[int, int]:
    usage = _mapping(meta.get("usage"))
    tokens_in = usage.get("prompt_tokens", usage.get("input_tokens"))
    tokens_out = usage.get("completion_tokens", usage.get("output_tokens"))
    return _int(tokens_in), _int(tokens_out)


def llm_events(
    record: SpanRecord, *, haystack_version: str | None = None, before: bool = False
) -> list[DeclaredEvent]:
    """``llm.request`` and ``llm.response`` of a generator span.

    With ``before``, only the request, declared before the model is called:
    its model is not known yet, Haystack gives it with the reply.
    """
    component_type = label(record.tags.get("haystack.component.type"))
    meta = _reply_meta(record.output)
    tokens_in, tokens_out = _usage(meta)
    base = {
        **_common(record, haystack_version),
        "api": _api(record),
        "provider": provider_of(component_type),
        "model": label(meta.get("model")) or "unknown",
        "request_id": record.span_id,
    }
    if component_type:
        base["component_type"] = component_type
    request = DeclaredEvent(
        "llm.request",
        {
            **base,
            "body_sha256": content_hash(request_body(record.input) if record.has_input else None),
            "tokens_in": tokens_in,
            "tokens_out": 0,
        },
    )
    if before:
        request.data["declared_before_call"] = True
        return [request]
    response = {
        **base,
        "body_sha256": content_hash(record.output if record.has_output else None),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "status": "ok" if record.error is None else "error",
    }
    finish = meta.get("finish_reason")
    if isinstance(finish, str) and finish.isidentifier():
        response["finish_reason"] = cut(finish, 64)
    failure = error_name(record.error)
    if failure:
        response["error"] = failure
    elif not record.has_output:
        response["response_missing"] = True
    return [request, DeclaredEvent("llm.response", response)]


def tool_identity(tool: object) -> ToolIdentity:
    """Server and class of a Haystack tool.

    MCP tools (``MCPTool`` of ``mcp-haystack``) get ``mcp:<host[:port]>`` for
    HTTP servers and ``mcp:stdio:<command file name>`` for local ones; every
    other tool gets ``haystack:local``.
    """
    if tool is None:
        return ToolIdentity()
    kind = cut(type(tool).__name__, 128)
    info = getattr(tool, "_server_info", None)
    if info is None:
        return ToolIdentity(tool_type=kind)
    host = api_host(getattr(info, "url", None) or getattr(info, "base_url", None))
    if host:
        return ToolIdentity(cut(f"mcp:{host}", MAX_LABEL_BYTES), kind)
    command = label(getattr(info, "command", None), 4096)
    if command:
        # The file name only: its directory and arguments can hold user names,
        # paths and tokens.
        name = command.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        return ToolIdentity(cut(f"mcp:stdio:{name}", MAX_LABEL_BYTES), kind)
    return ToolIdentity("mcp:unknown", kind)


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


@dataclass(frozen=True)
class _ToolRun:
    tool: str
    call_id: str
    args: object
    result: object = None
    has_result: bool = False
    failed: bool = False
    error: str | None = None


def _tool_step(record: SpanRecord) -> list[_ToolRun]:
    name = label(record.tags.get("haystack.tool.name")) or "unknown"
    failed = record.error is not None or record.tags.get("haystack.tool.error") is True
    error = error_name(record.error)
    output = record.output
    if not failed and isinstance(output, Mapping) and set(output) == {"error"}:
        failed = str(output["error"]).startswith(_TOOL_FAILURE_PREFIX)
    if failed and error is None:
        error = "ToolInvocationError"
    args = record.input if record.has_input else {}
    return [_ToolRun(name, record.span_id, args, output, record.has_output, failed, error)]


def _invoker_runs(record: SpanRecord) -> list[_ToolRun]:
    """The calls of one ``ToolInvoker`` run (Haystack 2.x), which has a single span."""
    calls = [
        call
        for message in _mapping(record.input).get("messages") or []
        for call in getattr(message, "tool_calls", None) or []
    ]
    results = [
        result
        for message in _mapping(record.output).get("tool_messages") or []
        for result in getattr(message, "tool_call_results", None) or []
    ]
    runs = []
    for index, call in enumerate(calls):
        match = next((r for r in results if getattr(r, "origin", None) == call), None)
        if match is not None:
            results.remove(match)
        failed = record.error is not None or getattr(match, "error", False) is True
        error = error_name(record.error) or ("ToolInvocationError" if failed else None)
        runs.append(
            _ToolRun(
                tool=label(getattr(call, "tool_name", None)) or "unknown",
                call_id=f"{record.span_id}-{index}",
                args=getattr(call, "arguments", None) or {},
                result=getattr(match, "result", None),
                has_result=match is not None,
                failed=failed,
                error=error,
            )
        )
    return runs


def tool_events(
    record: SpanRecord,
    identify: Callable[[str], ToolIdentity] = lambda _name: ToolIdentity(),
    *,
    haystack_version: str | None = None,
    before: bool = False,
) -> list[DeclaredEvent]:
    """``mcp.call`` and ``mcp.result`` for each tool call of a span (``before``: calls only)."""
    kind = span_kind(record.operation, record.tags)
    runs = _tool_step(record) if kind == TOOL else _invoker_runs(record)
    common = _common(record, haystack_version)
    events = []
    for run in runs:
        identity = identify(run.tool)
        base = {**common, "server": identity.server, "tool": run.tool, "call_id": run.call_id}
        if identity.tool_type:
            base["tool_type"] = identity.tool_type
        base["args_sha256"] = content_hash(run.args)
        if before:
            events.append(DeclaredEvent("mcp.call", {**base, "declared_before_call": True}))
            continue
        result = {
            **base,
            "result_sha256": content_hash(run.result if run.has_result else None),
            "status": "error" if run.failed else "ok",
        }
        if run.error:
            result["error"] = run.error
        elif not run.has_result:
            result["result_missing"] = True
        events += [DeclaredEvent("mcp.call", base), DeclaredEvent("mcp.result", result)]
    return events


def approval_event(
    record: SpanRecord, *, haystack_version: str | None = None
) -> DeclaredEvent | None:
    """``approval.decided`` for a confirmation strategy that answered (Haystack 3.1 and newer)."""
    decision = record.tags.get(f"{_CONFIRMATION}.decision")
    if decision not in {"confirm", "modify", "reject"}:
        return None
    strategy = label(record.tags.get(f"{_CONFIRMATION}.type")) or "unknown"
    tool = label(record.tags.get("haystack.tool.name")) or "unknown"
    data = {
        **_common(record, haystack_version),
        "request_id": record.span_id,
        "action": "tool_call",
        "tool": tool,
        "approver": cut(f"strategy:{strategy.rsplit('.', 1)[-1]}", MAX_LABEL_BYTES),
        "decision": "denied" if decision == "reject" else "approved",
        "args_sha256": content_hash(_mapping(record.input).get("tool_params") or {}),
    }
    if decision == "modify":
        data["arguments_modified"] = True
        final = _mapping(record.output).get("final_tool_params") or {}
        data["approved_args_sha256"] = content_hash(final)
    return DeclaredEvent("approval.decided", data)
