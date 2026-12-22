# SPDX-License-Identifier: Apache-2.0
"""Pure functions that turn LangChain callback arguments into declared events.

Nothing here needs a running chain: the functions read plain objects by
duck typing (``.type``, ``.content``, ``.generations``...) or dicts, so the
mapping can be tested on recorded payloads. See
``design/0004-langchain-connector.md`` for the rules.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from undenia.client import content_sha256

__all__ = [
    "AGENT_SOURCES",
    "DEFAULT_AGENT_ID",
    "DEFAULT_AGENT_SOURCES",
    "GENERIC_GRAPH_NAMES",
    "LOCAL_SERVER",
    "DeclaredEvent",
    "RunContext",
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
    "to_jsonable",
    "token_usage",
    "tool_args",
    "tool_name",
    "tool_result",
    "tool_server",
]

DEFAULT_AGENT_ID = "langchain"
AGENT_SOURCES = frozenset({"metadata", "graph", "node", "run_name"})
DEFAULT_AGENT_SOURCES: tuple[str, ...] = ("metadata", "graph", "run_name")
# The name LangGraph gives a compiled graph when the user gave none: not an identity.
GENERIC_GRAPH_NAMES = frozenset({"LangGraph"})
LOCAL_SERVER = "langchain:local"
# Metadata keys that name the MCP server of a tool. `undenia_mcp_server` is set
# by `with_mcp_server()`; the others are read in case an adapter sets them.
MCP_SERVER_KEYS = ("undenia_mcp_server", "mcp_server", "mcp_server_name")

MAX_AGENT_ID_BYTES = 256
MAX_AGENT_NAME_BYTES = 1024
MAX_LABEL_BYTES = 256
EMPTY = b""

_CHUNK_TYPES = {
    "AIMessageChunk": "ai",
    "HumanMessageChunk": "human",
    "SystemMessageChunk": "system",
    "ToolMessageChunk": "tool",
    "FunctionMessageChunk": "function",
    "ChatMessageChunk": "chat",
}


@dataclass(frozen=True)
class DeclaredEvent:
    """One event to declare: a SPEC §6 kind and its ``data`` (before sanitizing)."""

    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class RunContext:
    """Where a model or tool run sits: its LangGraph graph and node, if any."""

    graph: str | None = None
    node: str | None = None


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
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def to_jsonable(value: object, *, _depth: int = 0) -> Any:
    """JSON form of a value, used only to hash it.

    LangChain messages become their view (:func:`message_view`), other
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


def _is_message(value: object) -> bool:
    return (
        not isinstance(value, Mapping)
        and isinstance(getattr(value, "type", None), str)
        and hasattr(value, "content")
    )


def message_view(message: object) -> dict[str, Any]:
    """The part of a message that is hashed: what was said, not LangChain's bookkeeping.

    ``{"type", "content"}`` plus ``name``, ``tool_calls`` (``name``, ``args``,
    ``id``) and ``tool_call_id`` when present. Message ids, response metadata
    and usage are left out, so the same conversation hashes the same way in
    ``invoke`` and ``stream``, and in Python and TypeScript.
    """
    raw_type = _get(message, "type")
    kind = raw_type if isinstance(raw_type, str) else "unknown"
    kind = _CHUNK_TYPES.get(kind, kind)
    view: dict[str, Any] = {"type": kind, "content": to_jsonable(_get(message, "content"))}
    name = _get(message, "name")
    if isinstance(name, str) and name:
        view["name"] = name
    calls = _get(message, "tool_calls")
    if isinstance(calls, (list, tuple)) and calls:
        view["tool_calls"] = [
            {
                "name": _get(c, "name"),
                "args": to_jsonable(_get(c, "args")),
                "id": _get(c, "id"),
            }
            for c in calls
        ]
    call_id = _get(message, "tool_call_id")
    if isinstance(call_id, str) and call_id:
        view["tool_call_id"] = call_id
    return view


def request_body(messages: object = None, prompts: object = None) -> object:
    """What ``llm.request.body_sha256`` covers.

    Chat models: the list of message views of the run (LangChain starts one
    run per message list). Text LLMs: the prompt string. A batch of several
    lists or prompts is hashed as a list of them.
    """
    if isinstance(messages, (list, tuple)):
        lists = [
            [message_view(m) for m in group] if isinstance(group, (list, tuple)) else group
            for group in messages
        ]
        return lists[0] if len(lists) == 1 else lists
    if isinstance(prompts, (list, tuple)):
        return prompts[0] if len(prompts) == 1 else list(prompts)
    return None


def _generations(response: object) -> list[Any]:
    gens = _get(response, "generations")
    if not isinstance(gens, (list, tuple)):
        return []
    out: list[Any] = []
    for group in gens:
        if isinstance(group, (list, tuple)):
            out.extend(group)
    return out


def response_body(response: object) -> object:
    """What ``llm.response.body_sha256`` covers.

    The message view of the generated message (chat models) or the generated
    text (text LLMs); a list of them when the model returned several
    generations. Streaming: LangChain passes the aggregated generation to
    ``on_llm_end``, so the chunks are not hashed one by one.
    """
    items: list[object] = []
    for gen in _generations(response):
        message = _get(gen, "message")
        if message is not None:
            items.append(message_view(message))
        else:
            items.append(_get(gen, "text"))
    if not items:
        return None
    return items[0] if len(items) == 1 else items


def token_usage(response: object) -> tuple[int, int]:
    """``(tokens_in, tokens_out)``: the messages' ``usage_metadata``, else ``llm_output``."""
    tokens_in = tokens_out = 0
    found = False
    for gen in _generations(response):
        usage = _mapping(_get(_get(gen, "message"), "usage_metadata"))
        if usage:
            found = True
            tokens_in += _int(usage.get("input_tokens"))
            tokens_out += _int(usage.get("output_tokens"))
    if found:
        return tokens_in, tokens_out
    output = _mapping(_get(response, "llm_output"))
    for key in ("token_usage", "usage"):
        usage = _mapping(output.get(key))
        if usage:
            return (
                _int(usage.get("prompt_tokens", usage.get("input_tokens"))),
                _int(usage.get("completion_tokens", usage.get("output_tokens"))),
            )
    return 0, 0


def response_id(response: object) -> str | None:
    """The provider's id of the generated message, when the provider gave one.

    LangChain's own ids (``lc_run--…``, ``run-…``) are skipped: they only repeat the run id.
    """
    for gen in _generations(response):
        value = _str(_get(_get(gen, "message"), "id"))
        if value and not value.startswith(("lc_", "run-")):
            return cut(value)
    return None


def llm_provider(metadata: Mapping[str, Any], serialized: object) -> str:
    """``ls_provider`` from the run metadata, else the model class name, else ``unknown``."""
    value = _str(metadata.get("ls_provider"))
    if value:
        return cut(value)
    ids = _get(serialized, "id")
    if isinstance(ids, (list, tuple)) and ids and isinstance(ids[-1], str) and ids[-1]:
        return cut(ids[-1])
    return "unknown"


def llm_model(
    metadata: Mapping[str, Any], invocation_params: Mapping[str, Any], serialized: object
) -> str:
    """``ls_model_name``, else the model in the invocation parameters, else the class name."""
    for value in (
        metadata.get("ls_model_name"),
        invocation_params.get("model"),
        invocation_params.get("model_name"),
        invocation_params.get("model_id"),
        invocation_params.get("deployment_name"),
        _get(serialized, "name"),
    ):
        text = _str(value)
        if text:
            return cut(text)
    return "unknown"


def tool_name(serialized: object, run_name: object) -> str:
    """The tool's name: ``serialized["name"]``, else the run name, else ``unknown``."""
    return cut(_str(_get(serialized, "name")) or _str(run_name) or "unknown")


def tool_server(metadata: Mapping[str, Any]) -> str:
    """The MCP server a tool comes from, or ``langchain:local`` for a local tool."""
    for key in MCP_SERVER_KEYS:
        value = _str(metadata.get(key))
        if value:
            return cut(value)
    return LOCAL_SERVER


def tool_args(input_str: object, inputs: object) -> object:
    """What ``args_sha256`` covers: the parsed ``inputs`` if given, else the input string."""
    if isinstance(inputs, Mapping):
        return inputs
    return input_str


def tool_result(output: object) -> object:
    """What ``result_sha256`` covers: a ``ToolMessage`` as its view, anything else as is."""
    return output


def error_name(error: object) -> str:
    """The class name of an exception, never its message (it may quote user content)."""
    if isinstance(error, BaseException):
        return cut(type(error).__name__)
    return "Error"


def resolve_agent(
    metadata: Mapping[str, Any],
    context: RunContext,
    run_name: object,
    sources: Sequence[str] = DEFAULT_AGENT_SOURCES,
    default: str = DEFAULT_AGENT_ID,
) -> tuple[str, str]:
    """Return ``(agent_id, agent_name)`` for a run, from the first source that has a value.

    * ``metadata``: ``metadata["undenia_agent_id"]`` (name from ``undenia_agent_name``)
    * ``graph``: the name of the innermost LangGraph graph, unless it is LangGraph's default
    * ``node``: the LangGraph node
    * ``run_name``: the run name given with ``run_name=`` or ``.with_config()``
    """
    for source in sources:
        value: str | None = None
        name: str | None = None
        if source == "metadata":
            value = _str(metadata.get("undenia_agent_id"))
            name = _str(metadata.get("undenia_agent_name"))
        elif source == "graph":
            graph = _str(context.graph)
            value = graph if graph not in GENERIC_GRAPH_NAMES else None
        elif source == "node":
            value = _str(context.node) or _str(metadata.get("langgraph_node"))
        elif source == "run_name":
            value = _str(run_name)
        if value:
            return cut(value, MAX_AGENT_ID_BYTES), cut(name or value, MAX_AGENT_NAME_BYTES)
    return cut(default, MAX_AGENT_ID_BYTES), cut(default, MAX_AGENT_NAME_BYTES)


def run_extra(
    metadata: Mapping[str, Any],
    context: RunContext,
    parent_run_id: object,
    langchain_version: str | None,
) -> dict[str, Any]:
    """Members shared by every event of a run: correlation and ``via``."""
    extra: dict[str, Any] = {}
    if parent_run_id is not None and str(parent_run_id):
        extra["parent_id"] = cut(str(parent_run_id))
    if context.graph:
        extra["langgraph_graph"] = cut(context.graph)
    node = context.node or _str(metadata.get("langgraph_node"))
    if node:
        extra["langgraph_node"] = cut(node)
    step = metadata.get("langgraph_step")
    if isinstance(step, int) and not isinstance(step, bool):
        extra["langgraph_step"] = step
    thread = metadata.get("thread_id")
    if isinstance(thread, (str, int)) and not isinstance(thread, bool) and str(thread):
        # The thread id may be chosen by the application (a user id, an
        # email): only its hash leaves the process.
        extra["thread_sha256"] = content_sha256(str(thread))
    # Not `source`: the sensor and the gateway reserve that member and set it
    # to "declared" themselves.
    via: dict[str, Any] = {"name": "langchain"}
    if langchain_version:
        via["version"] = cut(langchain_version, 64)
    extra["via"] = via
    return extra
