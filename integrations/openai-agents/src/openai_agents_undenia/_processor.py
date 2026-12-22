# SPDX-License-Identifier: Apache-2.0
"""The OpenAI Agents SDK tracing processor that declares every call to Undenia."""

from __future__ import annotations

import contextlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any

from agents.tracing import Span, Trace, TracingProcessor
from undenia.client import Client, ClientStats

from ._mapping import (
    DEFAULT_AGENT_ID,
    MAX_AGENT_ID_BYTES,
    MAX_AGENT_NAME_BYTES,
    MAX_LABEL_BYTES,
    DeclaredEvent,
    SpanInfo,
    build_events,
    cut,
    guardrail_approval,
)

__all__ = ["AGENT_SOURCES", "ConnectorStats", "UndeniaTracingProcessor", "processor_from_env"]

ClientFactory = Callable[[str, str], Client]

AGENT_SOURCES = frozenset({"agent", "workflow"})
DEFAULT_AGENT_SOURCES: tuple[str, ...] = ("agent", "workflow")

# Bounds on what the processor keeps in memory between span start and trace end.
_MAX_SPANS = 100_000
_MAX_TRACES = 10_000


def _sdk_version() -> str | None:
    try:
        return version("openai-agents")
    except Exception:
        return None


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaTracingProcessor`, plus the sum of its clients' counters."""

    spans_recorded: int = 0
    spans_ignored: int = 0
    guardrails_denied: int = 0
    errors: int = 0
    clients: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


@dataclass
class _SpanNode:
    parent_id: str | None
    agent: str | None  # set on agent spans only


@dataclass
class _TraceState:
    workflow: str | None
    pending: dict[str, Any] = field(default_factory=dict)


class UndeniaTracingProcessor(TracingProcessor):
    """Tracing processor that declares generations, tool calls and MCP calls to Undenia.

    ::

        from agents import add_trace_processor
        from openai_agents_undenia import UndeniaTracingProcessor

        add_trace_processor(UndeniaTracingProcessor())

    Each finished generation or response span becomes ``llm.request`` +
    ``llm.response``; each function tool or MCP tool span becomes
    ``mcp.call`` + ``mcp.result``. Handoffs and guardrails are carried as
    extra members of the next events of the same trace, and a guardrail whose
    tripwire fires is also declared as ``approval.decided`` (``denied``).

    Only hashes of prompts, responses, tool arguments and results leave the
    process. A failure inside the processor never reaches the agent: it is
    counted in :attr:`stats` and passed to ``on_error``.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        agent_from: Sequence[str] = DEFAULT_AGENT_SOURCES,
        default_agent_id: str = DEFAULT_AGENT_ID,
        guardrail_approvals: bool = True,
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
        self._endpoint = endpoint
        self._token = token
        self._agent_from = tuple(agent_from)
        self._default_agent_id = default_agent_id
        self._guardrail_approvals = guardrail_approvals
        self._max_clients = max_clients
        self._client_options = client_options
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._spans: OrderedDict[str, _SpanNode] = OrderedDict()
        self._traces: OrderedDict[str, _TraceState] = OrderedDict()
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._sdk_version = _sdk_version()

    # -- TracingProcessor -------------------------------------------------------

    def on_trace_start(self, trace: Trace) -> None:
        try:
            name = getattr(trace, "name", None)
            with self._lock:
                self._traces[str(trace.trace_id)] = _TraceState(
                    workflow=name if isinstance(name, str) else None
                )
                while len(self._traces) > _MAX_TRACES:
                    self._traces.popitem(last=False)
        except Exception as exc:
            self._error(f"openai-agents-undenia: {type(exc).__name__}")

    def on_trace_end(self, trace: Trace) -> None:
        try:
            trace_id = str(trace.trace_id)
            with self._lock:
                self._traces.pop(trace_id, None)
        except Exception as exc:
            self._error(f"openai-agents-undenia: {type(exc).__name__}")

    def on_span_start(self, span: Span[Any]) -> None:
        # Only the parent link and the agent name are kept: the span's own
        # start time is read from the span when it ends.
        try:
            data = span.span_data
            agent = getattr(data, "name", None) if getattr(data, "type", None) == "agent" else None
            node = _SpanNode(
                parent_id=span.parent_id,
                agent=agent if isinstance(agent, str) and agent else None,
            )
            with self._lock:
                self._spans[str(span.span_id)] = node
                while len(self._spans) > _MAX_SPANS:
                    self._spans.popitem(last=False)
        except Exception as exc:
            self._error(f"openai-agents-undenia: {type(exc).__name__}")

    def on_span_end(self, span: Span[Any]) -> None:
        try:
            self._record(span)
        except Exception as exc:
            self._error(f"openai-agents-undenia: {type(exc).__name__}")

    def shutdown(self) -> None:
        self.close()

    def force_flush(self) -> None:
        self.flush()

    # -- public helpers -----------------------------------------------------------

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
        """Wait until every client has sent its queue. Returns False on timeout."""
        with self._lock:
            clients = list(self._clients.values())
        results = [c.flush(timeout) for c in clients]  # flush every client, even after a timeout
        return all(results)

    def close(self, timeout: float = 5.0) -> bool:
        """Flush and close every client. The processor can still be used afterwards."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        results = [c.close(timeout) for c in clients]
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
        return all(results)

    # -- internals ------------------------------------------------------------------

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

    def _error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break the agent.
            with contextlib.suppress(Exception):
                self._on_error(message)

    def _agent_of(self, parent_id: str | None, workflow: str | None) -> str:
        """Name of the closest enclosing agent span, else the workflow, else the default."""
        for source in self._agent_from:
            if source == "agent":
                seen = 0
                current = parent_id
                with self._lock:
                    while current is not None and seen < 256:
                        node = self._spans.get(current)
                        if node is None:
                            break
                        if node.agent:
                            return node.agent
                        current = node.parent_id
                        seen += 1
            elif source == "workflow" and workflow:
                return workflow
        return self._default_agent_id

    def _dropped_so_far(self) -> int:
        s = self.stats
        return s.dropped_queue_full + s.dropped_after_retries + s.rejected

    def _record(self, span: Span[Any]) -> None:
        data = span.span_data
        kind = getattr(data, "type", None)
        trace_id = str(span.trace_id)
        span_id = str(span.span_id)
        with self._lock:
            state = self._traces.get(trace_id)
            # Children end before their parent, so the parent chain is still
            # known when a call span ends.
            node = self._spans.pop(span_id, None)
        parent_id = span.parent_id if node is None else node.parent_id
        workflow = state.workflow if state else None
        info = SpanInfo(
            trace_id=trace_id,
            span_id=span_id,
            parent_id=parent_id,
            started_at=span.started_at,
            ended_at=span.ended_at,
            error=span.error,
            workflow=workflow,
        )
        events: list[DeclaredEvent] = []
        if kind == "handoff":
            self._remember(state, data, handoff=True)
        elif kind == "guardrail":
            self._remember(state, data, handoff=False)
            if self._guardrail_approvals:
                approval = guardrail_approval(data, info, sdk_version=self._sdk_version)
                if approval is not None:
                    events.append(approval)
                    with self._lock:
                        self._stats.guardrails_denied += 1
        else:
            events = build_events(data, info, sdk_version=self._sdk_version)
            if events and state is not None:
                with self._lock:
                    pending, state.pending = state.pending, {}
                for event in events:
                    event.data.update(pending)
        if not events:
            if kind not in {"handoff", "guardrail"}:
                with self._lock:
                    self._stats.spans_ignored += 1
            return
        agent = cut(self._agent_of(parent_id, workflow), MAX_AGENT_NAME_BYTES)
        agent_id = cut(agent, MAX_AGENT_ID_BYTES)
        dropped = self._dropped_so_far()
        client = self._client(agent_id, agent)
        for event in events:
            if dropped:
                # Chained with the event: a reader sees that earlier events of
                # this process never reached Undenia.
                event.data["connector_dropped"] = dropped
            client.emit(event.kind, event.data)
        with self._lock:
            self._stats.spans_recorded += 1

    def _remember(self, state: _TraceState | None, data: object, *, handoff: bool) -> None:
        """Keep a handoff or a guardrail result for the next events of the trace."""
        if state is None:
            return
        with self._lock:
            pending = state.pending
            if handoff:
                for attr, key in (("from_agent", "handoff_from"), ("to_agent", "handoff_to")):
                    value = getattr(data, attr, None)
                    if isinstance(value, str) and value:
                        pending[key] = cut(value, MAX_LABEL_BYTES)
                return
            name = getattr(data, "name", None)
            if not isinstance(name, str) or not name:
                return
            label = cut(name, MAX_LABEL_BYTES)
            checked: list[str] = pending.setdefault("guardrails", [])
            if label not in checked and len(checked) < 32:
                checked.append(label)
            if getattr(data, "triggered", False) is True:
                fired: list[str] = pending.setdefault("guardrail_triggered", [])
                if label not in fired and len(fired) < 32:
                    fired.append(label)


def processor_from_env(environ: Mapping[str, str] | None = None) -> UndeniaTracingProcessor:
    """Build the processor from environment variables.

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` are read by the SDK client;
    ``UNDENIA_OPENAI_AGENTS_AGENT_FROM`` is a comma-separated list of agent
    sources (``agent``, ``workflow``); ``UNDENIA_OPENAI_AGENTS_DEFAULT_AGENT``
    is the agent id used when none matches.
    """
    env = os.environ if environ is None else environ
    sources = [
        s.strip() for s in env.get("UNDENIA_OPENAI_AGENTS_AGENT_FROM", "").split(",") if s.strip()
    ]
    return UndeniaTracingProcessor(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        agent_from=sources or DEFAULT_AGENT_SOURCES,
        default_agent_id=env.get("UNDENIA_OPENAI_AGENTS_DEFAULT_AGENT") or DEFAULT_AGENT_ID,
    )
