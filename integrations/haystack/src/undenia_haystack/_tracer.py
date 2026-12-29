# SPDX-License-Identifier: Apache-2.0
"""The Haystack tracer that declares every model call and tool call to Undenia."""

from __future__ import annotations

import contextlib
import contextvars
import datetime as _dt
import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from haystack import tracing
from haystack.tracing import Span, Tracer
from undenia.client import Client, ClientStats
from undenia.encoding import uuid7

from ._mapping import (
    APPROVAL,
    DEFAULT_AGENT_ID,
    LLM,
    MAX_AGENT_ID_BYTES,
    MAX_AGENT_NAME_BYTES,
    TOOL,
    TOOL_INVOKER,
    DeclaredEvent,
    SpanRecord,
    ToolIdentity,
    approval_event,
    cut,
    label,
    llm_events,
    request_body,
    span_kind,
    to_jsonable,
    tool_events,
    tool_identity,
)

__all__ = [
    "AGENT_SOURCES",
    "ConnectorStats",
    "UndeniaSpan",
    "UndeniaStrictModeError",
    "UndeniaTracer",
    "enable",
]

ClientFactory = Callable[[str, str], Client]

AGENT_SOURCES = frozenset({"pipeline", "component"})
DEFAULT_AGENT_SOURCES: tuple[str, ...] = ("pipeline", "component")
REFUSAL_MESSAGE = "Undenia could not record this call (strict mode): the call was not made."

_MAX_ANCESTORS = 256
_TRUE = frozenset({"1", "true", "yes", "on"})
_log = logging.getLogger("undenia_haystack")

_INPUT_TAGS = frozenset(
    {
        "haystack.component.input",
        "haystack.agent.step.llm.input",
        "haystack.agent.step.tool.input",
        "haystack.agent.hook.human_in_the_loop.strategy.input",
    }
)
_OUTPUT_TAGS = frozenset(
    {
        "haystack.component.output",
        "haystack.agent.step.llm.output",
        "haystack.agent.step.tool.output",
        "haystack.agent.hook.human_in_the_loop.strategy.output",
    }
)


class UndeniaStrictModeError(RuntimeError):
    """Raised in strict mode when Undenia could not record a call; the call did not run."""

    def __init__(self, message: str = REFUSAL_MESSAGE) -> None:
        super().__init__(message)


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaTracer`, plus the sum of its clients' counters."""

    spans_recorded: int = 0
    strict_declared: int = 0
    strict_refused: int = 0
    errors: int = 0
    clients: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


def _haystack_version() -> str | None:
    try:
        return version("haystack-ai")
    except Exception:
        return None


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)


class UndeniaSpan(Span):
    """A Haystack span seen by Undenia, and by the wrapped tracer when there is one."""

    def __init__(
        self, tracer: UndeniaTracer, operation: str, tags: dict[str, Any], parent: Span | None
    ) -> None:
        self._tracer = tracer
        self._parent = parent if isinstance(parent, UndeniaSpan) else None
        self._inner: Span | None = None
        self._kind = span_kind(operation, tags)
        self._tools: object = tags.get("haystack.agent.tools")
        self._has_inner_llm = False
        self._declared = False  # the call half was accepted before the call (strict mode)
        self._refused = False
        up: SpanRecord | None = self._parent._record if self._parent else None
        self._record: SpanRecord = SpanRecord(
            operation=operation,
            tags=dict(tags),
            trace_id=up.trace_id if up else uuid7(),
            span_id=uuid7(),
            parent_id=up.span_id if up else None,
            started_at=_now(),
        )

    # -- Span ---------------------------------------------------------------------

    def set_tag(self, key: str, value: Any) -> None:
        self._record.tags[key] = value
        if self._inner is not None:
            self._inner.set_tag(key, value)

    def set_content_tag(self, key: str, value: Any) -> None:
        # Called whether or not Haystack's content tracing is on: Undenia
        # hashes the content here, and the wrapped tracer applies its own rule.
        if self._inner is not None:
            self._inner.set_content_tag(key, value)
        self._tracer._content(self, key, value)

    def raw_span(self) -> Any:
        return self._inner.raw_span() if self._inner is not None else self

    def get_correlation_data_for_logs(self) -> dict[str, Any]:
        return self._inner.get_correlation_data_for_logs() if self._inner is not None else {}

    # -- lookups --------------------------------------------------------------------

    def _lineage(self) -> Iterator[UndeniaSpan]:
        """This span, then its ancestors."""
        span: UndeniaSpan | None = self
        for _ in range(_MAX_ANCESTORS):
            if span is None:
                return
            yield span
            span = span._parent

    def _pipeline_name(self) -> str | None:
        for span in self._lineage():
            metadata = span._record.tags.get("haystack.pipeline.metadata")
            name = label(metadata.get("name")) if isinstance(metadata, Mapping) else None
            if name:
                return name
        return None

    def _component_name(self) -> str | None:
        """The component this call belongs to, by its name in the pipeline.

        For a call made by an agent: the agent's own component.
        """
        lineage = list(self._lineage())
        agent = next(
            (i for i, s in enumerate(lineage) if s._record.operation == "haystack.agent.run"), 0
        )
        for span in lineage[agent:]:
            if span._record.operation == "haystack.component.run":
                return label(span._record.tags.get("haystack.component.name"))
        return None

    def _identify(self, name: str) -> ToolIdentity:
        """Find a tool by name among those given to the closest agent or tool invoker."""
        for span in self._lineage():
            for tool in _flatten(span._tools):
                if getattr(tool, "name", None) == name:
                    return tool_identity(tool)
        return ToolIdentity()


def _flatten(tools: object) -> Iterator[object]:
    """Tools of a list, a ``Toolset``, or a list of both."""
    if tools is None or isinstance(tools, (str, bytes, Mapping)):
        return
    if isinstance(tools, Iterable):
        for item in tools:
            if hasattr(item, "name"):
                yield item
            else:
                yield from _flatten(item)


class UndeniaTracer(Tracer):
    """Haystack tracer that declares generator runs and tool calls to Undenia.

    ::

        import undenia_haystack

        undenia_haystack.enable()

    or, to choose the settings and the tracer it wraps::

        from haystack import tracing
        from undenia_haystack import UndeniaTracer

        tracing.enable_tracing(UndeniaTracer(wrapped=my_opentelemetry_tracer))

    Haystack has one tracer at a time: ``wrapped`` is another tracer that
    keeps receiving every span.

    Only hashes of messages, replies, tool arguments and results leave the
    process. ``HAYSTACK_CONTENT_TRACING_ENABLED`` is not needed, and stays off
    for the wrapped tracer. A failure inside the connector never reaches the
    pipeline: it is counted in :attr:`stats` and passed to ``on_error``.

    With ``strict=True``, each call is declared before it runs, and
    :class:`UndeniaStrictModeError` stops it when Undenia does not accept the
    declaration.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        wrapped: Tracer | None = None,
        agent_from: Sequence[str] = DEFAULT_AGENT_SOURCES,
        default_agent_id: str = DEFAULT_AGENT_ID,
        strict: bool = False,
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
        self.wrapped = wrapped
        self._endpoint = endpoint
        self._token = token
        self._agent_from = tuple(agent_from)
        self._default_agent_id = default_agent_id
        self._strict = strict
        self._max_clients = max_clients
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._client_options = client_options
        self._version = _haystack_version()
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._current: contextvars.ContextVar[UndeniaSpan | None] = contextvars.ContextVar(
            "undenia_haystack_span", default=None
        )

    # -- Tracer -----------------------------------------------------------------------

    @contextlib.contextmanager
    def trace(
        self,
        operation_name: str,
        tags: dict[str, Any] | None = None,
        parent_span: Span | None = None,
    ) -> Iterator[Span]:
        """Open a span around a Haystack operation; declare it when it is a call."""
        parent = parent_span if parent_span is not None else self._current.get()
        span = UndeniaSpan(self, operation_name, tags or {}, parent)
        with self._inner_span(operation_name, tags, parent_span) as inner:
            span._inner = inner
            token = self._current.set(span)
            try:
                yield span
            except BaseException as exc:
                self._finish(span, exc)
                raise
            else:
                self._finish(span, None)
            finally:
                # The span can be closed from another context when an async
                # generator is abandoned; there is nothing to restore then.
                with contextlib.suppress(ValueError):
                    self._current.reset(token)

    def current_span(self) -> Span | None:
        return self._current.get()

    @contextlib.contextmanager
    def _inner_span(
        self, operation: str, tags: dict[str, Any] | None, parent: Span | None
    ) -> Iterator[Span | None]:
        if self.wrapped is None:
            yield None
            return
        inner_parent = parent._inner if isinstance(parent, UndeniaSpan) else parent
        with self.wrapped.trace(operation, tags=tags, parent_span=inner_parent) as inner:
            yield inner

    # -- public helpers -----------------------------------------------------------------

    @property
    def strict(self) -> bool:
        return self._strict

    @property
    def stats(self) -> ConnectorStats:
        with self._lock:
            out = ConnectorStats(**vars(self._stats))
            clients = list(self._clients.values())
            retired = ClientStats(**vars(self._retired))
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
        """Wait until every event is sent. Returns False on timeout."""
        with self._lock:
            clients = list(self._clients.values())
        done = [c.flush(timeout) for c in clients]  # every client, even after a timeout
        return all(done)

    def close(self, timeout: float = 5.0) -> bool:
        """Send what is queued and close the clients. The tracer can still be used afterwards."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        done = [self._retire(c, timeout) for c in clients]
        return all(done)

    # -- what a span gives ----------------------------------------------------------------

    def _content(self, span: UndeniaSpan, key: str, value: Any) -> None:
        """Keep a span's input or output; in strict mode, declare the call on its input."""
        if span._kind is None:
            return
        try:
            record = span._record
            if key in _INPUT_TAGS:
                record.input, record.has_input = value, True
                if isinstance(value, Mapping) and value.get("tools") is not None:
                    self._remember_tools(span, value["tools"])
                if span._kind == LLM:
                    # Taken now: an agent goes on changing its messages.
                    record.input = to_jsonable(request_body(value))
                elif span._kind == TOOL:
                    record.input = to_jsonable(value)
            elif key in _OUTPUT_TAGS:
                record.output, record.has_output = value, True
                return
            else:
                return
        except Exception as exc:
            self._error(f"undenia-haystack: {type(exc).__name__}")
        if self._strict and span._kind != APPROVAL and not span._declared:
            self._gate(span)

    @staticmethod
    def _remember_tools(span: UndeniaSpan, tools: object) -> None:
        span._tools = tools
        # An agent's model call and its tool calls are siblings under the step:
        # the step keeps the tools the model was given.
        if span._parent is not None and span._parent._record.operation == "haystack.agent.step":
            span._parent._tools = tools

    def _gate(self, span: UndeniaSpan) -> None:
        """Declare the call now; raise :class:`UndeniaStrictModeError` if Undenia refuses it."""
        accepted = False
        try:
            events = self._events(span, before=True)
            client = self._client_for(span)
            # One after the other: the first refusal is enough to stop the call.
            accepted = all(client.send_now(e.kind, e.data) for e in events)
        except Exception as exc:  # fail closed
            self._error(f"undenia-haystack: strict: {type(exc).__name__}")
        with self._lock:
            if accepted:
                self._stats.strict_declared += 1
            else:
                self._stats.strict_refused += 1
        if not accepted:
            span._refused = True
            _log.warning(REFUSAL_MESSAGE)
            raise UndeniaStrictModeError()
        span._declared = True

    def _finish(self, span: UndeniaSpan, error: BaseException | None) -> None:
        try:
            record = span._record
            record.ended_at = _now()
            record.error = error
            if span._kind is None:
                return
            if span._kind == LLM:
                # A generator that runs other generators (a fallback) already
                # has one span for each of them: recording it too would count
                # the call twice.
                if span._has_inner_llm and not span._declared:
                    return
                for above in span._lineage():
                    above._has_inner_llm = True
                    if above._kind == LLM and above is not span:
                        break
            events = self._events(span)
            if span._refused:
                for event in events:
                    event.data["strict_refused"] = True
                    if event.kind in {"llm.response", "mcp.result"}:
                        event.data["status"] = "blocked"
            elif span._declared:
                events = [e for e in events if e.kind in {"llm.response", "mcp.result"}]
                for event in events:
                    event.data["declared_before_call"] = True
            if not events:
                return
            client = self._client_for(span)
            dropped = self._dropped_so_far()
            for event in events:
                if dropped:
                    # Chained with the event: a reader sees that earlier
                    # events of this process never reached Undenia.
                    event.data["connector_dropped"] = dropped
                client.emit(event.kind, event.data)
            with self._lock:
                self._stats.spans_recorded += 1
        except Exception as exc:
            self._error(f"undenia-haystack: {type(exc).__name__}")
        finally:
            # An open child keeps its ancestors: let go of their content.
            span._record.input = span._record.output = None

    def _events(self, span: UndeniaSpan, *, before: bool = False) -> list[DeclaredEvent]:
        record = span._record
        record.pipeline = span._pipeline_name()
        record.component = span._component_name()
        if span._kind == LLM:
            return llm_events(record, haystack_version=self._version, before=before)
        if span._kind in {TOOL, TOOL_INVOKER}:
            return tool_events(
                record, span._identify, haystack_version=self._version, before=before
            )
        event = approval_event(record, haystack_version=self._version)
        return [event] if event is not None else []

    # -- clients ------------------------------------------------------------------------

    def _client_for(self, span: UndeniaSpan) -> Client:
        """The client of the agent this span belongs to; agents beyond ``max_clients`` share one."""
        name = self._agent_of(span)
        agent_id = cut(name, MAX_AGENT_ID_BYTES)
        evicted = None
        with self._lock:
            client = self._clients.get(agent_id)
            if client is not None:
                self._clients.move_to_end(agent_id)
                return client
            client = self._factory(agent_id, cut(name, MAX_AGENT_NAME_BYTES))
            self._clients[agent_id] = client
            if len(self._clients) > self._max_clients:
                _, evicted = self._clients.popitem(last=False)
        if evicted is not None:
            threading.Thread(target=self._retire, args=(evicted, 5.0), daemon=True).start()
        return client

    def _agent_of(self, span: UndeniaSpan) -> str:
        for source in self._agent_from:
            name = span._pipeline_name() if source == "pipeline" else span._component_name()
            if name:
                return name
        return self._default_agent_id

    def _default_factory(self, agent_id: str, agent_name: str) -> Client:
        return Client(
            self._endpoint,
            agent_id=agent_id,
            agent_name=agent_name,
            token=self._token,
            on_error=self._on_error,
            **self._client_options,
        )

    def _retire(self, client: Client, timeout: float) -> bool:
        done = client.close(timeout)
        s = client.stats
        with self._lock:
            r = self._retired
            r.queued += s.queued
            r.sent += s.sent
            r.dropped_queue_full += s.dropped_queue_full
            r.dropped_after_retries += s.dropped_after_retries
            r.rejected += s.rejected
            r.last_error = s.last_error or r.last_error
        return done

    def _dropped_so_far(self) -> int:
        s = self.stats
        return s.dropped_queue_full + s.dropped_after_retries + s.rejected

    def _error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break the pipeline.
            with contextlib.suppress(Exception):
                self._on_error(message)


def enable(
    endpoint: str | None = None, *, environ: Mapping[str, str] | None = None, **options: Any
) -> UndeniaTracer:
    """Turn the connector on, keeping the tracer Haystack already has.

    Left out, the settings come from the environment: ``UNDENIA_ENDPOINT`` and
    ``UNDENIA_TOKEN``, ``UNDENIA_HAYSTACK_AGENT_FROM`` (comma-separated:
    ``pipeline``, ``component``), ``UNDENIA_HAYSTACK_DEFAULT_AGENT`` and
    ``UNDENIA_HAYSTACK_STRICT``. Called again, it replaces the previous
    Undenia tracer instead of wrapping it.
    """
    env = os.environ if environ is None else environ
    current = tracing.tracer.actual_tracer if tracing.is_tracing_enabled() else None
    previous = current if isinstance(current, UndeniaTracer) else None
    options.setdefault("wrapped", previous.wrapped if previous is not None else current)
    options.setdefault("token", env.get("UNDENIA_TOKEN") or None)
    sources = [
        s.strip() for s in env.get("UNDENIA_HAYSTACK_AGENT_FROM", "").split(",") if s.strip()
    ]
    options.setdefault("agent_from", sources or DEFAULT_AGENT_SOURCES)
    options.setdefault(
        "default_agent_id", env.get("UNDENIA_HAYSTACK_DEFAULT_AGENT") or DEFAULT_AGENT_ID
    )
    options.setdefault("strict", env.get("UNDENIA_HAYSTACK_STRICT", "").strip().lower() in _TRUE)
    tracer = UndeniaTracer(endpoint or env.get("UNDENIA_ENDPOINT") or None, **options)
    tracing.enable_tracing(tracer)
    if previous is not None:
        previous.close()
    return tracer
