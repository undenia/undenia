# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn LlamaIndex instrumentation payloads into declared events.

Nothing here needs a running LlamaIndex: the functions read plain objects by
duck typing (``.role``, ``.blocks``, ``.raw``...) or dicts, so the mapping can
be tested on recorded payloads. See ``design/0014-llamaindex-connector.md``
for the rules.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from undenia.client import content_sha256

__all__ = [
    "AGENT_SOURCES",
    "DEFAULT_AGENT_ID",
    "DEFAULT_AGENT_SOURCES",
    "GENERIC_AGENT_NAMES",
    "GENERIC_WORKFLOW_NAMES",
    "LOCAL_SERVER",
    "TAG_AGENT_ID",
    "TAG_AGENT_NAME",
    "AgentContext",
    "DeclaredEvent",
    "completion_response_body",
    "cut",
    "error_name",
    "hash_value",
    "llm_model",
    "llm_provider",
    "message_view",
    "request_body",
    "resolve_agent",
    "response_body",
    "response_id",
    "span_method",
    "to_jsonable",
    "token_usage",
    "tool_args",
    "tool_result",
]

DEFAULT_AGENT_ID = "llamaindex"
AGENT_SOURCES = frozenset({"tags", "agent", "workflow"})
DEFAULT_AGENT_SOURCES: tuple[str, ...] = ("tags", "agent", "workflow")
# Names LlamaIndex gives when the user gave none: not an identity.
GENERIC_AGENT_NAMES = frozenset({"Agent"})
GENERIC_WORKFLOW_NAMES = frozenset({"Workflow", "AgentWorkflow"})
LOCAL_SERVER = "llamaindex:local"
# Instrument tags (``llama_index.core.instrumentation.instrument_tags``) that
# name the agent; set by ``undenia_agent()``.
TAG_AGENT_ID = "undenia_agent_id"
TAG_AGENT_NAME = "undenia_agent_name"
# The random id the workflow runtime gives each run (not content).
TAG_RUN_ID = "llamaindex.run_id"

MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
EMPTY = b""

# ``Class.method-<uuid4>``: the id LlamaIndex's dispatcher gives a method span.
_SPAN_ID = re.compile(r"^(?P<owner>.+)\.(?P<method>[A-Za-z_][A-Za-z0-9_]*)-[0-9a-fA-F-]{36}$")


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class AgentContext:
    """What the spans above a call say about who made it."""

    agent: str | None = None
    workflow: str | None = None


def cut(value: str, limit: int = MAX_LABEL_BYTES) -> str:
    """``value`` cut to at most ``limit`` UTF-8 bytes, on a character boundary."""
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


def _get(obj: object, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(name)
    try:
        return getattr(obj, name, None)
    except Exception:  # a property that raises is "absent"
        return None


def span_method(span_id: object) -> tuple[str, str] | None:
    """``(owner, method)`` of a dispatcher span id ``Owner.method-<uuid>``, else None."""
    if not isinstance(span_id, str):
        return None
    match = _SPAN_ID.match(span_id)
    if match is None:
        return None
    return match.group("owner"), match.group("method")


def _is_message(value: object) -> bool:
    return (
        not isinstance(value, Mapping)
        and _get(value, "role") is not None
        and (hasattr(value, "blocks") or hasattr(value, "content"))
    )


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of a value, used only to hash it.

    LlamaIndex chat messages become their view (:func:`message_view`), other
    Pydantic objects ``model_dump(mode="json")``, unknown objects their
    ``str``. The result is hashed with RFC 8785, so key order does not matter.
    """
    if _depth > 30:
        return "<nested too deeply>"
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return content_sha256(bytes(value))
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v, _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v, _depth=_depth + 1) for v in value]
    if _is_message(value):
        return message_view(value)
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


def hash_value(value: object) -> str:
    """SHA-256 (base64url) of a value: a string as UTF-8, anything else as JCS of its JSON form."""
    if value is None:
        return content_sha256(EMPTY)
    return content_sha256(to_jsonable(value))


def _enum_value(value: object) -> object:
    inner = getattr(value, "value", None)
    return inner if isinstance(inner, str) else value


def _tool_call_view(call: object) -> dict[str, Any]:
    """``{"id", "name", "args"}`` of a tool call, whatever its shape.

    Shapes seen: OpenAI ``ChatCompletionMessageToolCall`` / ``ChoiceDeltaToolCall``
    (``id``, ``function.name``, ``function.arguments``), LlamaIndex
    ``ToolSelection`` (``tool_id``, ``tool_name``, ``tool_kwargs``) and
    ``ToolCallBlock`` (``tool_call_id``, ``tool_name``, ``tool_kwargs``).
    """
    function = _get(call, "function")
    if function is not None:
        return {
            "id": _get(call, "id"),
            "name": _get(function, "name"),
            "args": to_jsonable(_get(function, "arguments")),
        }
    name = _get(call, "tool_name")
    if name is not None:
        call_id = _get(call, "tool_id")
        if call_id is None:
            call_id = _get(call, "tool_call_id")
        return {"id": call_id, "name": name, "args": to_jsonable(_get(call, "tool_kwargs"))}
    return {"id": _get(call, "id"), "name": _get(call, "name"), "args": to_jsonable(call)}


def message_view(message: object) -> dict[str, Any]:
    """The part of a chat message that is hashed: what was said, not LlamaIndex's bookkeeping.

    ``{"role", "content"}``, where ``content`` is the text of the message (one
    string, a list when it has several non-empty text blocks, ``None`` when
    it has none), plus ``blocks`` (the other blocks: images, documents, thinking...),
    ``tool_calls`` (each ``{"id", "name", "args"}``), ``tool_call_id`` and
    ``name`` when present. Usage, raw provider payloads and other
    ``additional_kwargs`` are left out, so the same conversation hashes the
    same way with ``chat`` and ``stream_chat``.
    """
    role = _enum_value(_get(message, "role"))
    view: dict[str, Any] = {"role": role if isinstance(role, str) else "unknown"}
    texts: list[str] = []
    others: list[Any] = []
    calls: list[dict[str, Any]] = []
    blocks = _get(message, "blocks")
    if isinstance(blocks, (list, tuple)):
        for block in blocks:
            kind = _enum_value(_get(block, "block_type"))
            if kind == "text":
                text = _get(block, "text")
                text = text if isinstance(text, str) else str(text)
                if text:
                    # Streaming adds an empty text block before tool calls.
                    texts.append(text)
            elif kind == "tool_call":
                calls.append(_tool_call_view(block))
            else:
                others.append(to_jsonable(block))
    else:
        content = _get(message, "content")
        if isinstance(content, str):
            texts.append(content)
        elif content is not None:
            others.append(to_jsonable(content))
    view["content"] = texts[0] if len(texts) == 1 else (texts or None)
    if others:
        view["blocks"] = others
    extra = _mapping(_get(message, "additional_kwargs"))
    listed = extra.get("tool_calls")
    if isinstance(listed, (list, tuple)):
        # Recent LlamaIndex keeps each tool call twice: as a ``ToolCallBlock``
        # and in ``additional_kwargs``. Count it once.
        seen = {c["id"] for c in calls if c["id"] is not None}
        for item in listed:
            view_of = _tool_call_view(item)
            if view_of["id"] is None or view_of["id"] not in seen:
                calls.append(view_of)
    if calls:
        view["tool_calls"] = calls
    call_id = _str(extra.get("tool_call_id"))
    if call_id:
        view["tool_call_id"] = call_id
    name = _str(extra.get("name"))
    if name:
        view["name"] = name
    return view


def request_body(messages: object = None, prompt: object = None) -> object:
    """What ``llm.request.body_sha256`` covers: the message views, or the prompt string."""
    if isinstance(messages, (list, tuple)):
        return [message_view(m) for m in messages]
    if isinstance(prompt, str):
        return prompt
    return None


def response_body(response: object) -> object:
    """What ``llm.response.body_sha256`` covers for a chat call: the answer's message view.

    Streaming: LlamaIndex passes the last ``ChatResponse`` to the end event,
    whose message holds the whole answer, so the chunks are not hashed one by one.
    """
    message = _get(response, "message")
    if message is None:
        return None
    return message_view(message)


def completion_response_body(response: object) -> object:
    """What ``llm.response.body_sha256`` covers for a completion call: the generated text."""
    text = _get(response, "text")
    return text if isinstance(text, str) else None


def _usage_pair(usage: object) -> tuple[int, int] | None:
    if usage is None:
        return None
    tokens_in = _get(usage, "prompt_tokens")
    if tokens_in is None:
        tokens_in = _get(usage, "input_tokens")
    tokens_out = _get(usage, "completion_tokens")
    if tokens_out is None:
        tokens_out = _get(usage, "output_tokens")
    if tokens_in is None and tokens_out is None:
        return None
    return _int(tokens_in), _int(tokens_out)


def token_usage(response: object) -> tuple[int, int]:
    """``(tokens_in, tokens_out)``: ``raw.usage``, else ``additional_kwargs``, else zeros."""
    found = _usage_pair(_get(_get(response, "raw"), "usage"))
    if found is None:
        found = _usage_pair(_mapping(_get(response, "additional_kwargs")) or None)
    if found is None:
        found = _usage_pair(_mapping(_get(response, "raw")).get("usage_metadata"))
    return found or (0, 0)


def response_id(response: object) -> str | None:
    """The provider's id of the answer (``raw.id``), when the provider gave one."""
    value = _str(_get(_get(response, "raw"), "id"))
    return cut(value) if value else None


def llm_provider(module: object, class_name: object, model_dict: Mapping[str, Any]) -> str:
    """The provider of a LlamaIndex LLM.

    The integration package of its class (``llama_index.llms.openai...`` →
    ``openai``), else the class name, else ``model_dict["class_name"]``, else ``unknown``.
    """
    if isinstance(module, str) and module.startswith("llama_index.llms."):
        part = module.split(".")[2]
        if part:
            return cut(part)
    for value in (class_name, model_dict.get("class_name")):
        text = _str(value)
        if text and text != "base_component":
            return cut(text)
    return "unknown"


def llm_model(model_dict: Mapping[str, Any]) -> str:
    """``model_dict["model"]``, else ``model_name`` / ``model_id`` / ``deployment_name``."""
    for key in ("model", "model_name", "model_id", "deployment_name", "engine"):
        text = _str(model_dict.get(key))
        if text:
            return cut(text)
    return "unknown"


def tool_args(arguments: Mapping[str, Any], drop: str | None = None) -> object:
    """What ``args_sha256`` covers: the arguments of the tool's ``call`` / ``acall``.

    ``call(*args, **kwargs)`` gives ``{"kwargs": {...}}``: the keyword
    arguments alone are hashed (what the model asked for), or
    ``{"args": [...], "kwargs": {...}}`` when there are positional arguments.
    ``drop`` names an argument left out (the workflow ``Context`` a tool may receive).
    """
    args = dict(arguments)
    if set(args) <= {"args", "kwargs"}:
        positional = args.get("args") or ()
        keywords = dict(_mapping(args.get("kwargs")))
        if drop:
            keywords.pop(drop, None)
        if not positional:
            return keywords
        return {"args": list(positional), "kwargs": keywords}
    if drop:
        args.pop(drop, None)
    return args


def tool_result(output: object) -> tuple[object, bool]:
    """``(what result_sha256 covers, is_error)``: a ``ToolOutput``'s ``content``, ``is_error``."""
    if output is not None and not isinstance(output, (str, Mapping)) and hasattr(output, "content"):
        return _get(output, "content"), _get(output, "is_error") is True
    return output, False


def error_name(error: object) -> str:
    """The class name of an exception, never its message (it may quote user content)."""
    if isinstance(error, BaseException):
        return cut(type(error).__name__)
    return "Error"


def resolve_agent(
    tags: Mapping[str, Any],
    context: AgentContext,
    sources: Sequence[str] = DEFAULT_AGENT_SOURCES,
    default: str = DEFAULT_AGENT_ID,
) -> tuple[str, str]:
    """Return ``(agent_id, agent_name)`` for a call, from the first source that has a value.

    * ``tags``: the instrument tag ``undenia_agent_id`` (name from ``undenia_agent_name``)
    * ``agent``: the name of the LlamaIndex agent running (``FunctionAgent(name=...)``,
      the current agent of an ``AgentWorkflow``), unless it is the default ``Agent``
    * ``workflow``: the class name of the workflow running, unless generic
    """
    for source in sources:
        value: str | None = None
        name: str | None = None
        if source == "tags":
            value = _str(tags.get(TAG_AGENT_ID))
            name = _str(tags.get(TAG_AGENT_NAME))
        elif source == "agent":
            agent = _str(context.agent)
            value = agent if agent not in GENERIC_AGENT_NAMES else None
        elif source == "workflow":
            workflow = _str(context.workflow)
            value = workflow if workflow not in GENERIC_WORKFLOW_NAMES else None
        if value:
            return cut(value, MAX_AGENT_ID_BYTES), cut(name or value, MAX_AGENT_NAME_BYTES)
    return cut(default, MAX_AGENT_ID_BYTES), cut(default, MAX_AGENT_NAME_BYTES)


def call_extra(
    parent_id: object,
    context: AgentContext,
    tags: Mapping[str, Any],
    llamaindex_version: str | None,
) -> dict[str, Any]:
    """Members shared by every event of a call: correlation and ``via``."""
    extra: dict[str, Any] = {}
    if isinstance(parent_id, str) and parent_id:
        extra["parent_id"] = cut(parent_id)
    if context.workflow:
        extra["llamaindex_workflow"] = cut(context.workflow)
    if context.agent:
        extra["llamaindex_agent"] = cut(context.agent)
    run_id = _str(tags.get(TAG_RUN_ID))
    if run_id:
        extra["llamaindex_run_id"] = cut(run_id)
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "llamaindex"}
    if llamaindex_version:
        via["version"] = cut(llamaindex_version, 64)
    extra["via"] = via
    return extra
