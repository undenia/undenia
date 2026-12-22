# SPDX-License-Identifier: Apache-2.0
"""The recorder: a LlamaIndex event handler and span handler that declare calls to Undenia."""

from __future__ import annotations

import contextlib
import inspect
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from llama_index.core.base.llms.base import BaseLLM
from llama_index.core.instrumentation import get_dispatcher  # type: ignore[attr-defined]
from llama_index.core.instrumentation.event_handlers import BaseEventHandler
from llama_index.core.instrumentation.events import BaseEvent
from llama_index.core.instrumentation.span import BaseSpan
from llama_index.core.instrumentation.span_handlers import BaseSpanHandler
from llama_index.core.tools.types import BaseTool
from llama_index.core.workflow import Workflow
from pydantic import PrivateAttr
from undenia.client import Client, ClientStats

from ._mapping import (
    AGENT_SOURCES,
    DEFAULT_AGENT_ID,
    DEFAULT_AGENT_SOURCES,
    LOCAL_SERVER,
    AgentContext,
    DeclaredEvent,
    call_extra,
    completion_response_body,
    cut,
    error_name,
    hash_value,
    llm_model,
    llm_provider,
    request_body,
    resolve_agent,
    response_body,
    response_id,
    span_method,
    token_usage,
    tool_args,
    tool_result,
)

__all__ = [
    "MCP_SERVER_ATTR",
    "ConnectorStats",
    "UndeniaEventHandler",
    "UndeniaRecorder",
    "UndeniaSpanHandler",
    "recorder_from_env",
]

ClientFactory = Callable[[str, str], Client]

# The attribute `with_mcp_server()` sets on a tool.
MCP_SERVER_ATTR = "undenia_mcp_server"

# Bounds of the in-memory maps: a call that never ends (a crashed thread, a
# stream the application stopped reading) must not grow them forever.
MAX_PENDING = 10_000
MAX_SPANS = 50_000
MAX_PARENT_WALK = 64
# `BaseTool.__call__` is the abstract method of a plain tool; `call` / `acall`
# those of `AsyncBaseTool` (FunctionTool, QueryEngineTool...).
_TOOL_METHODS = frozenset({"__call__", "call", "acall"})


def _llamaindex_version() -> str | None:
    try:
        return version("llama-index-core")
    except Exception:  # pragma: no cover - always installed with this package
        return None


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaRecorder`, plus the sum of its clients' counters."""

    llm_calls: int = 0
    tool_calls: int = 0
    nested_skipped: int = 0
    unmatched_ends: int = 0
    pending_evicted: int = 0
    spans_evicted: int = 0
    errors: int = 0
    clients: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


@dataclass
class _Span:
    """What the recorder remembers of an open LlamaIndex span."""

    parent: str | None
    kind: str = ""  # "llm", "tool", "run" or "" (anything else)
    instance: int = 0  # id() of the LLM or tool
    wrapped: int = 0  # id() of the tool a tool adapter wraps
    module: str = ""
    class_name: str = ""
    agent: str | None = None  # agent named by a workflow step's input event
    tool_call_id: str | None = None
    workflow: str | None = None
    current_agent: str | None = None  # run spans: the last agent a step named


@dataclass
class _Pending:
    kind: str  # "llm" or "tool"
    client: Client
    base: dict[str, Any]
    started: float
    args_sha256: str = ""
    streamed: bool = False
    completion: bool = False
    # LLM calls: (id() of the LLM, id() of the last message or the prompt).
    same_call: tuple[int, int] | None = None


class UndeniaRecorder:
    """Declares every LLM call and tool call LlamaIndex makes to Undenia.

    ::

        from undenia_llamaindex import UndeniaRecorder

        recorder = UndeniaRecorder()  # local sensor, or UNDENIA_ENDPOINT
        recorder.attach()             # the root dispatcher: every LLM and tool

    Chat and completion calls become ``llm.request`` (at start) and
    ``llm.response`` (at end or error), paired by span id; tool calls become
    ``mcp.call`` and ``mcp.result``. Only hashes of messages, prompts,
    answers, tool arguments and results leave the process. A failure inside
    the recorder never reaches LlamaIndex: it is counted in :attr:`stats` and
    passed to ``on_error``.

    ``client_or_endpoint`` is an endpoint (``unix://``, ``pipe://``,
    ``https://``), or an SDK :class:`~undenia.client.Client`; with a client,
    every event is declared under that client's agent and ``agent_from`` is
    not used.
    """

    def __init__(
        self,
        client_or_endpoint: Client | str | None = None,
        *,
        token: str | None = None,
        agent_from: Sequence[str] = DEFAULT_AGENT_SOURCES,
        default_agent_id: str = DEFAULT_AGENT_ID,
        max_clients: int = 256,
        client_factory: ClientFactory | None = None,
        on_error: Callable[[str], None] | None = None,
        **client_options: Any,
    ) -> None:
        unknown = [s for s in agent_from if s not in AGENT_SOURCES]
        if unknown:
            raise ValueError(f"unknown agent sources: {', '.join(unknown)}")
        if not default_agent_id:
            raise ValueError("default_agent_id must not be empty")
        if not 1 <= max_clients <= 100_000:
            raise ValueError("max_clients out of range")
        self._fixed: Client | None = None
        self._endpoint: str | None = None
        if isinstance(client_or_endpoint, Client):
            self._fixed = client_or_endpoint
        elif client_or_endpoint is not None:
            self._endpoint = client_or_endpoint
        self._token = token
        self._agent_from = tuple(agent_from)
        self._default_agent_id = default_agent_id
        self._max_clients = max_clients
        self._client_options = client_options
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._pending: OrderedDict[str, _Pending] = OrderedDict()
        self._spans: OrderedDict[str, _Span] = OrderedDict()
        self._skipped: OrderedDict[str, None] = OrderedDict()
        self._same_call: dict[tuple[int, int], str] = {}
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._version = _llamaindex_version()
        self.event_handler = UndeniaEventHandler(self)
        self.span_handler = UndeniaSpanHandler(self)
        self._attached: list[Any] = []

    # -- attaching ------------------------------------------------------------------

    def attach(self, dispatcher: Any = None) -> UndeniaRecorder:
        """Add the event and span handlers to ``dispatcher`` (default: the root dispatcher).

        Every LlamaIndex dispatcher propagates to the root, so the root sees
        every LLM and tool call of the process. Attaching twice to the same
        dispatcher is a no-op. Returns the recorder.
        """
        if dispatcher is None:
            dispatcher = get_dispatcher()
        with self._lock:
            if any(d is dispatcher for d in self._attached):
                return self
            self._attached.append(dispatcher)
        dispatcher.add_event_handler(self.event_handler)
        dispatcher.add_span_handler(self.span_handler)
        return self

    def detach(self) -> None:
        """Remove the handlers from every dispatcher they were added to, then flush."""
        with self._lock:
            dispatchers, self._attached = self._attached, []
        for d in dispatchers:
            d.event_handlers = [h for h in d.event_handlers if h is not self.event_handler]
            d.span_handlers = [h for h in d.span_handlers if h is not self.span_handler]
        self.flush()

    # -- events (LLM calls) -----------------------------------------------------------

    def handle_event(self, event: Any) -> None:
        try:
            name = event.class_name()
            if name == "LLMChatStartEvent":
                messages = getattr(event, "messages", None)
                self._llm_start(event, request_body(messages=messages), messages, False)
            elif name == "LLMCompletionStartEvent":
                prompt = getattr(event, "prompt", None)
                self._llm_start(event, request_body(prompt=prompt), prompt, True)
            elif name in ("LLMChatInProgressEvent", "LLMCompletionInProgressEvent"):
                key = self._llm_key(event, self._payload_of(event))
                with self._lock:
                    pending = self._pending.get(key)
                    if pending is not None:
                        pending.streamed = True
            elif name in ("LLMChatEndEvent", "LLMCompletionEndEvent"):
                self._llm_end(event, self._payload_of(event))
            elif name == "ExceptionEvent":
                # A streamed call that failed while streaming: its span has
                # already exited, the event carries the span id.
                span_id = getattr(event, "span_id", None)
                if isinstance(span_id, str):
                    self._llm_error(span_id, getattr(event, "exception", None), quiet=True)
        except Exception as exc:
            self._error(exc)

    @staticmethod
    def _payload_of(event: Any) -> object:
        messages = getattr(event, "messages", None)
        return messages if messages is not None else getattr(event, "prompt", None)

    @staticmethod
    def _llm_key(event: Any, payload: object) -> str:
        span_id = getattr(event, "span_id", None)
        if isinstance(span_id, str) and span_id:
            return span_id
        # No span (an LLM whose methods are not instrumented): the start and
        # end events share the same message objects (in a new list) or prompt.
        if isinstance(payload, (list, tuple)) and payload:
            payload = payload[-1]
        return f"anon:{id(payload)}"

    def _llm_start(self, event: Any, body: object, payload: object, completion: bool) -> None:
        key = self._llm_key(event, payload)
        span_id = getattr(event, "span_id", None)
        span_id = span_id if isinstance(span_id, str) and span_id else None
        tags = getattr(event, "tags", None)
        tags = tags if isinstance(tags, Mapping) else {}
        model_dict = getattr(event, "model_dict", None)
        model_dict = model_dict if isinstance(model_dict, Mapping) else {}
        with self._lock:
            span = self._spans.get(span_id) if span_id else None
            same_call: tuple[int, int] | None = None
            if span is not None and span.kind == "llm":
                last = payload[-1] if isinstance(payload, (list, tuple)) and payload else payload
                same_call = (span.instance, id(last))
                if (
                    self._inside_same(span, "llm")
                    or self._same_call.get(same_call) in self._pending
                ):
                    # `achat` that calls `chat` on the same LLM, or a stream
                    # whose generator calls `stream_chat` with the same
                    # messages (CustomLLM and many wrappers do): one call,
                    # declared once, by the outer call.
                    self._skip(key)
                    return
            parent = span.parent if span is not None else None
            context, _ = self._context(span_id)
        base: dict[str, Any] = {
            **call_extra(parent, context, tags, self._version),
            "provider": llm_provider(
                span.module if span else None, span.class_name if span else None, model_dict
            ),
            "model": llm_model(model_dict),
            "request_id": cut(key if span_id else str(getattr(event, "id_", key))),
            "call_type": "completion" if completion else "chat",
        }
        client = self._client_for(tags, context)
        self._emit(
            client,
            DeclaredEvent(
                "llm.request",
                {**base, "body_sha256": hash_value(body), "tokens_in": 0, "tokens_out": 0},
            ),
        )
        pending = _Pending(
            "llm", client, base, time.monotonic(), completion=completion, same_call=same_call
        )
        self._remember(key, pending)
        with self._lock:
            self._stats.llm_calls += 1

    def _llm_end(self, event: Any, payload: object) -> None:
        key = self._llm_key(event, payload)
        pending = self._take(key, "llm")
        if pending is None:
            return
        response = getattr(event, "response", None)
        body = completion_response_body(response) if pending.completion else response_body(response)
        tokens_in, tokens_out = token_usage(response)
        data: dict[str, Any] = {
            **pending.base,
            "body_sha256": hash_value(body),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "duration_ms": _elapsed_ms(pending.started),
        }
        the_id = response_id(response)
        if the_id:
            data["response_id"] = the_id
        if pending.streamed:
            data["stream"] = True
        self._emit(pending.client, DeclaredEvent("llm.response", data))

    def _llm_error(self, key: str, error: object, *, quiet: bool = False) -> bool:
        with self._lock:
            if key in self._skipped:
                del self._skipped[key]
                return True
            pending = self._pending.get(key)
            if pending is None or pending.kind != "llm":
                if not quiet:
                    self._stats.unmatched_ends += 1
                return False
            del self._pending[key]
            self._forget(pending)
        data: dict[str, Any] = {
            **pending.base,
            "body_sha256": hash_value(None),
            "tokens_in": 0,
            "tokens_out": 0,
            "duration_ms": _elapsed_ms(pending.started),
            "error": error_name(error),
        }
        if pending.streamed:
            data["stream"] = True
        self._emit(pending.client, DeclaredEvent("llm.response", data))
        return True

    # -- spans (tool calls, and the context of every call) ------------------------------

    def span_enter(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any,
        parent_id: str | None,
        tags: Mapping[str, Any] | None,
    ) -> None:
        try:
            span = _Span(parent=parent_id if isinstance(parent_id, str) else None)
            method = span_method(id_)
            is_workflow = isinstance(instance, Workflow)
            if is_workflow and method and method[1] == "run":
                span.kind = "run"
                span.workflow = type(instance).__name__
                name = getattr(instance, "name", None)
                span.agent = name if isinstance(name, str) and name else None
            elif instance is None or is_workflow:
                # Workflow steps: llama-index-workflows 2 calls them unbound
                # (no instance), version 1 bound to the workflow.
                event = bound_args.arguments.get("ev")
                if event is not None:
                    # A workflow step: AgentInput / AgentSetup name the agent,
                    # ToolCall carries the model's tool call id.
                    agent = getattr(event, "current_agent_name", None)
                    if isinstance(agent, str) and agent:
                        span.agent = agent
                    call_id = getattr(event, "tool_id", None)
                    if isinstance(call_id, str) and call_id:
                        span.tool_call_id = call_id
            elif isinstance(instance, BaseLLM):
                span.kind = "llm"
                span.instance = id(instance)
                span.module = type(instance).__module__
                span.class_name = type(instance).__name__
            elif isinstance(instance, BaseTool) and method and method[1] in _TOOL_METHODS:
                span.kind = "tool"
                span.instance = id(instance)
                wrapped = getattr(instance, "base_tool", None)
                span.wrapped = id(wrapped) if wrapped is not None else 0
            with self._lock:
                self._spans[id_] = span
                if len(self._spans) > MAX_SPANS:
                    self._spans.popitem(last=False)
                    self._stats.spans_evicted += 1
                if span.agent and span.kind != "run":
                    run = self._run_above(span)
                    if run is not None:
                        run.current_agent = span.agent
                nested = span.kind == "tool" and self._inside_same(span, "tool")
            if span.kind == "tool":
                if nested:
                    with self._lock:
                        self._skip(id_)
                else:
                    self._tool_start(id_, span, bound_args, instance, tags or {})
        except Exception as exc:
            self._error(exc)

    def span_exit(self, id_: str, result: Any) -> None:
        try:
            with self._lock:
                span = self._spans.pop(id_, None)
                if span is None or span.kind != "tool":
                    # An LLM span exits when a stream starts, before its end
                    # event: LLM calls end with their events, not their span.
                    return
                if id_ in self._skipped:
                    del self._skipped[id_]
                    return
            self._tool_end(id_, result)
        except Exception as exc:
            self._error(exc)

    def span_drop(self, id_: str, err: BaseException | None) -> None:
        try:
            with self._lock:
                span = self._spans.pop(id_, None)
                pending = self._pending.get(id_)
            if pending is not None and pending.kind == "llm":
                self._llm_error(id_, err)
            elif span is not None and span.kind == "tool":
                self._tool_error(id_, err)
            else:
                with self._lock:
                    self._skipped.pop(id_, None)
        except Exception as exc:
            self._error(exc)

    def _tool_start(
        self,
        id_: str,
        span: _Span,
        bound_args: inspect.BoundArguments,
        instance: Any,
        tags: Mapping[str, Any],
    ) -> None:
        with self._lock:
            context, call_id = self._context(id_)
        metadata = getattr(instance, "metadata", None)
        name = getattr(metadata, "name", None)
        server = getattr(instance, MCP_SERVER_ATTR, None)
        base: dict[str, Any] = {
            **call_extra(span.parent, context, tags, self._version),
            "server": cut(server) if isinstance(server, str) and server else LOCAL_SERVER,
            "tool": cut(name) if isinstance(name, str) and name else "unknown",
            "call_id": cut(id_),
        }
        if call_id:
            base["tool_call_id"] = cut(call_id)
        drop = getattr(instance, "ctx_param_name", None)
        args_sha = hash_value(
            tool_args(bound_args.arguments, drop if isinstance(drop, str) else None)
        )
        client = self._client_for(tags, context)
        self._emit(client, DeclaredEvent("mcp.call", {**base, "args_sha256": args_sha}))
        self._remember(id_, _Pending("tool", client, base, time.monotonic(), args_sha))
        with self._lock:
            self._stats.tool_calls += 1

    def _tool_end(self, id_: str, result: Any) -> None:
        pending = self._take(id_, "tool")
        if pending is None:
            return
        content, is_error = tool_result(result)
        data: dict[str, Any] = {
            **pending.base,
            "args_sha256": pending.args_sha256,
            "result_sha256": hash_value(content),
            "duration_ms": _elapsed_ms(pending.started),
        }
        if is_error:
            # The tool reported an error in its output rather than raising.
            data["tool_status"] = "error"
        self._emit(pending.client, DeclaredEvent("mcp.result", data))

    def _tool_error(self, id_: str, err: BaseException | None) -> None:
        pending = self._take(id_, "tool")
        if pending is None:
            return
        data: dict[str, Any] = {
            **pending.base,
            "args_sha256": pending.args_sha256,
            "result_sha256": hash_value(None),
            "duration_ms": _elapsed_ms(pending.started),
            "error": error_name(err),
        }
        self._emit(pending.client, DeclaredEvent("mcp.result", data))

    # -- public helpers -----------------------------------------------------------------

    @property
    def stats(self) -> ConnectorStats:
        with self._lock:
            out = ConnectorStats(**vars(self._stats))
            clients = list(self._clients.values())
            retired = ClientStats(**vars(self._retired))
        if self._fixed is not None:
            clients.append(self._fixed)
        out.clients = len(clients)
        for s in [retired, *(c.stats for c in clients)]:
            out.queued += s.queued
            out.sent += s.sent
            out.dropped_queue_full += s.dropped_queue_full
            out.dropped_after_retries += s.dropped_after_retries
            out.rejected += s.rejected
            out.last_error = s.last_error or out.last_error
        return out

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until every client has sent its queue. Returns False on timeout."""
        results = [c.flush(timeout) for c in self._all_clients()]
        return all(results)

    def close(self, timeout: float = 5.0) -> bool:
        """Flush and close the clients the recorder created (not a client passed to it).

        The recorder can still be used afterwards: it creates new clients.
        """
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        results = [c.close(timeout) for c in clients]
        if self._fixed is not None:
            results.append(self._fixed.flush(timeout))
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
        return all(results)

    # -- internals ------------------------------------------------------------------------

    def _walk(self, span_id: str | None) -> Iterator[tuple[str, _Span]]:
        """The span and the spans above it, innermost first. Call with the lock held."""
        current = span_id
        for _ in range(MAX_PARENT_WALK):
            if current is None:
                return
            span = self._spans.get(current)
            if span is None:
                return
            yield current, span
            current = span.parent

    def _inside_same(self, span: _Span, kind: str) -> bool:
        """Whether a call of the same LLM / tool is already pending (or skipped) above ``span``."""
        for span_id, above in self._walk(span.parent):
            if above.kind != kind or (
                span_id not in self._pending and span_id not in self._skipped
            ):
                continue
            if above.instance == span.instance or (
                above.wrapped and above.wrapped == span.instance
            ):
                return True
        return False

    def _run_above(self, span: _Span) -> _Span | None:
        for _, above in self._walk(span.parent):
            if above.kind == "run":
                return above
        return None

    def _context(self, span_id: str | None) -> tuple[AgentContext, str | None]:
        """The agent and workflow running a call, and the model's tool call id, if any."""
        agent: str | None = None
        call_id: str | None = None
        workflow: str | None = None
        for _, span in self._walk(span_id):
            if call_id is None and span.tool_call_id:
                call_id = span.tool_call_id
            if span.kind == "run":
                workflow = span.workflow
                agent = agent or span.agent or span.current_agent
                break
            if agent is None and span.agent:
                agent = span.agent
        return AgentContext(agent=agent, workflow=workflow), call_id

    def _skip(self, key: str) -> None:
        """Remember a nested span whose end must be ignored. Call with the lock held."""
        self._skipped[key] = None
        self._stats.nested_skipped += 1
        if len(self._skipped) > MAX_PENDING:
            self._skipped.popitem(last=False)

    def _all_clients(self) -> list[Client]:
        with self._lock:
            clients = list(self._clients.values())
        if self._fixed is not None:
            clients.append(self._fixed)
        return clients

    def _client_for(self, tags: Mapping[str, Any], context: AgentContext) -> Client:
        if self._fixed is not None:
            return self._fixed
        agent_id, agent_name = resolve_agent(
            tags, context, self._agent_from, self._default_agent_id
        )
        return self._client(agent_id, agent_name)

    def _remember(self, key: str, pending: _Pending) -> None:
        with self._lock:
            self._pending[key] = pending
            if pending.same_call is not None:
                self._same_call[pending.same_call] = key
            if len(self._pending) > MAX_PENDING:
                _, evicted = self._pending.popitem(last=False)
                self._forget(evicted)
                self._stats.pending_evicted += 1

    def _forget(self, pending: _Pending) -> None:
        """Drop a finished call from the same-call index. Call with the lock held."""
        if pending.same_call is None:
            return
        key = self._same_call.get(pending.same_call)
        if key is not None and self._pending.get(key) in (None, pending):
            del self._same_call[pending.same_call]

    def _take(self, key: str, kind: str) -> _Pending | None:
        with self._lock:
            if key in self._skipped:
                del self._skipped[key]
                return None
            pending = self._pending.get(key)
            if pending is None or pending.kind != kind:
                self._stats.unmatched_ends += 1
                return None
            del self._pending[key]
            self._forget(pending)
            return pending

    def _default_factory(self, agent_id: str, agent_name: str) -> Client:
        return Client(
            self._endpoint,
            agent_id=agent_id,
            agent_name=agent_name,
            token=self._token,
            on_error=self._on_error,
            **self._client_options,
        )

    def _absorb(self, s: ClientStats) -> None:
        r = self._retired
        r.queued += s.queued
        r.sent += s.sent
        r.dropped_queue_full += s.dropped_queue_full
        r.dropped_after_retries += s.dropped_after_retries
        r.rejected += s.rejected
        r.last_error = s.last_error or r.last_error

    def _client(self, agent_id: str, agent_name: str) -> Client:
        evicted: Client | None = None
        with self._lock:
            client = self._clients.get(agent_id)
            if client is not None:
                self._clients.move_to_end(agent_id)
                return client
            client = self._factory(agent_id, agent_name)
            self._clients[agent_id] = client
            if len(self._clients) > self._max_clients:
                _, evicted = self._clients.popitem(last=False)
        if evicted is not None:
            threading.Thread(target=self._retire, args=(evicted,), daemon=True).start()
        return client

    def _retire(self, client: Client) -> None:
        client.close(timeout=5.0)
        with self._lock:
            self._absorb(client.stats)

    def _dropped_so_far(self) -> int:
        s = self.stats
        return s.dropped_queue_full + s.dropped_after_retries + s.rejected

    def _emit(self, client: Client, event: DeclaredEvent) -> None:
        dropped = self._dropped_so_far()
        if dropped:
            # Chained with the event: a reader sees that earlier events of
            # this process never reached Undenia.
            event.data["connector_dropped"] = dropped
        client.emit(event.kind, event.data)

    def _error(self, exc: BaseException) -> None:
        message = f"llama-index-instrumentation-undenia: {type(exc).__name__}"
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break LlamaIndex.
            with contextlib.suppress(Exception):
                self._on_error(message)


class UndeniaEventHandler(BaseEventHandler):
    """The LlamaIndex event handler of an :class:`UndeniaRecorder` (LLM calls)."""

    _recorder: UndeniaRecorder = PrivateAttr()

    def __init__(self, recorder: UndeniaRecorder) -> None:
        super().__init__()
        self._recorder = recorder

    @classmethod
    def class_name(cls) -> str:
        return "UndeniaEventHandler"

    def handle(self, event: BaseEvent, **kwargs: Any) -> None:
        self._recorder.handle_event(event)


class UndeniaSpanHandler(BaseSpanHandler[BaseSpan]):
    """The LlamaIndex span handler of an :class:`UndeniaRecorder` (tool calls, context).

    It keeps no span objects of its own (``open_spans`` stays empty): the
    recorder keeps what it needs in bounded maps.
    """

    _recorder: UndeniaRecorder = PrivateAttr()

    def __init__(self, recorder: UndeniaRecorder) -> None:
        super().__init__()
        self._recorder = recorder

    @classmethod
    def class_name(cls) -> str:
        return "UndeniaSpanHandler"

    def span_enter(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        parent_id: str | None = None,
        tags: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._recorder.span_enter(id_, bound_args, instance, parent_id, tags)

    def span_exit(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        result: Any | None = None,
        **kwargs: Any,
    ) -> None:
        self._recorder.span_exit(id_, result)

    def span_drop(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        err: BaseException | None = None,
        **kwargs: Any,
    ) -> None:
        self._recorder.span_drop(id_, err)

    def new_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        parent_span_id: str | None = None,
        tags: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        return None  # pragma: no cover - span_enter is overridden

    def prepare_to_exit_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        result: Any | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        return None  # pragma: no cover - span_exit is overridden

    def prepare_to_drop_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        err: BaseException | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        return None  # pragma: no cover - span_drop is overridden


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def recorder_from_env(environ: Mapping[str, str] | None = None) -> UndeniaRecorder:
    """Build a recorder from environment variables.

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` are read by the SDK client;
    ``UNDENIA_LLAMAINDEX_AGENT_FROM`` is a comma-separated list of agent
    sources; ``UNDENIA_LLAMAINDEX_DEFAULT_AGENT`` is the agent id used when
    none matches.
    """
    env = os.environ if environ is None else environ
    sources = [
        s.strip() for s in env.get("UNDENIA_LLAMAINDEX_AGENT_FROM", "").split(",") if s.strip()
    ]
    return UndeniaRecorder(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        agent_from=sources or DEFAULT_AGENT_SOURCES,
        default_agent_id=env.get("UNDENIA_LLAMAINDEX_DEFAULT_AGENT") or DEFAULT_AGENT_ID,
    )
