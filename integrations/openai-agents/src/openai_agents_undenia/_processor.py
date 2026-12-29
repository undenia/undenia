# SPDX-License-Identifier: Apache-2.0
"""The OpenAI Agents SDK tracing processor that declares every call to Undenia."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any

from agents import RunHooks
from agents.tracing import Span, Trace, TracingProcessor, get_current_span, get_current_trace
from undenia.client import Client, ClientStats
from undenia.encoding import uuid7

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
    llm_request_before,
    response_only,
    tool_call_before,
)
from ._strict import REFUSAL_MESSAGE, Pending, StrictRunHooks, UndeniaStrictModeError

__all__ = [
    "AGENT_SOURCES",
    "ConnectorStats",
    "UndeniaStrictModeError",
    "UndeniaTracingProcessor",
    "processor_from_env",
]

ClientFactory = Callable[[str, str], Client]

AGENT_SOURCES = frozenset({"agent", "workflow"})
DEFAULT_AGENT_SOURCES: tuple[str, ...] = ("agent", "workflow")

# Bounds on what the processor keeps in memory between span start and trace end.
_MAX_SPANS = 100_000
_MAX_TRACES = 10_000
_LLM_SPANS = frozenset({"generation", "response", "transcription", "speech"})
_log = logging.getLogger("openai_agents_undenia")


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

    With ``strict=True``, the hooks returned by :meth:`run_hooks` (passed to
    ``Runner.run(..., hooks=...)``) declare each model call and tool call
    before it runs and raise :class:`UndeniaStrictModeError` when Undenia does
    not accept the declaration within ``strict_timeout`` seconds. The
    processor then declares only the response half, so no call is recorded
    twice.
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
        strict: bool = False,
        strict_timeout: float = 2.0,
        **client_options: Any,
    ) -> None:
        unknown = [s for s in agent_from if s not in AGENT_SOURCES]
        if unknown:
            raise ValueError(f"unknown agent sources: {', '.join(unknown)}")
        if not default_agent_id:
            raise ValueError("default_agent_id must not be empty")
        if not 1 <= max_clients <= 100_000:
            raise ValueError("max_clients out of range")
        if not 0 < strict_timeout <= 60:
            raise ValueError("strict_timeout out of range")
        self._strict = strict
        self._strict_timeout = strict_timeout
        # Calls declared before they ran: model calls by (trace, parent span),
        # tool calls by their function span (else by trace and tool name).
        self._pending_llm = Pending()
        self._pending_tools = Pending()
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
        # Clients evicted from ``_clients`` that a background thread is still
        # flushing and closing. Their counters stay in ``stats`` and
        # ``flush``/``close`` wait for them, so no event is lost at shutdown.
        self._retiring: dict[int, Client] = {}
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
            retiring = list(self._retiring.values())
            retired = ClientStats(**vars(self._retired))
        out.clients = len(clients)
        for s in [retired, *(c.stats for c in [*clients, *retiring])]:
            out.queued += s.queued
            out.sent += s.sent
            out.dropped_queue_full += s.dropped_queue_full
            out.dropped_after_retries += s.dropped_after_retries
            out.rejected += s.rejected
            out.last_error = s.last_error or out.last_error
        return out

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until every client, retiring ones included, has sent its queue.

        Returns False on timeout.
        """
        with self._lock:
            clients = [*self._clients.values(), *self._retiring.values()]
        results = [c.flush(timeout) for c in clients]  # flush every client, even after a timeout
        return all(results)

    def close(self, timeout: float = 5.0) -> bool:
        """Flush and close every client, retiring ones included.

        The processor can still be used afterwards.
        """
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            retiring = list(self._retiring.values())
        results = [c.close(timeout) for c in [*clients, *retiring]]
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
            for c in retiring:
                self._absorb_retired(c)
        return all(results)

    @property
    def strict(self) -> bool:
        """Whether :meth:`run_hooks` gates calls on Undenia."""
        return self._strict

    def run_hooks(self, wrapped: RunHooks[Any] | None = None) -> StrictRunHooks:
        """Run hooks for ``Runner.run(..., hooks=...)``: strict mode when the processor is strict.

        ``wrapped`` is the application's own ``RunHooks``, called after the check.
        """
        return StrictRunHooks(self, wrapped)

    # -- strict mode ----------------------------------------------------------------

    async def _strict_llm(self, agent: Any, system_prompt: Any, input_items: Any) -> None:
        if not self._strict:
            return
        trace, span = get_current_trace(), get_current_span()
        trace_id = str(trace.trace_id) if trace is not None else None
        parent_id = str(span.span_id) if span is not None else None
        workflow = getattr(trace, "name", None) if trace is not None else None
        token = uuid7()
        event = llm_request_before(
            request_id=token,
            model=getattr(agent, "model", None),
            instructions=system_prompt,
            input_items=input_items,
            trace_id=trace_id,
            parent_id=parent_id,
            workflow=workflow if isinstance(workflow, str) else None,
            sdk_version=self._sdk_version,
        )
        await self._gate(event, agent, workflow)
        if trace_id is not None:
            self._pending_llm.push((trace_id, parent_id), token)

    async def _strict_tool(self, context: Any, agent: Any, tool: Any) -> None:
        if not self._strict:
            return
        trace, span = get_current_trace(), get_current_span()
        trace_id = str(trace.trace_id) if trace is not None else None
        workflow = getattr(trace, "name", None) if trace is not None else None
        data = getattr(span, "span_data", None)
        in_span = getattr(data, "type", None) == "function"
        name = (getattr(data, "name", None) if in_span else None) or getattr(tool, "name", None)
        origin = getattr(tool, "_tool_origin", None)
        server = getattr(origin, "mcp_server_name", None)
        if span is None:
            token, parent_id = uuid7(), None
        elif in_span:
            token, parent_id = str(span.span_id), span.parent_id
        else:
            token, parent_id = uuid7(), str(span.span_id)
        event = tool_call_before(
            call_id=token,
            tool=str(name) if name else "unknown",
            server=server if isinstance(server, str) else None,
            arguments=getattr(context, "tool_arguments", None),
            trace_id=trace_id,
            parent_id=parent_id,
            workflow=workflow if isinstance(workflow, str) else None,
            sdk_version=self._sdk_version,
        )
        await self._gate(event, agent, workflow)
        if in_span:
            self._pending_tools.push(token, token)
        elif trace_id is not None:
            self._pending_tools.push((trace_id, event.data["tool"]), token)

    async def _gate(self, event: DeclaredEvent, agent: Any, workflow: Any) -> None:
        """Send ``event`` now; raise :class:`UndeniaStrictModeError` if Undenia did not take it."""
        try:
            label = self._hook_agent(agent, workflow if isinstance(workflow, str) else None)
            client = self._client(cut(label, MAX_AGENT_ID_BYTES), label)
            accepted = await asyncio.wait_for(
                asyncio.to_thread(client.send_now, event.kind, event.data),
                timeout=self._strict_timeout,
            )
        except Exception as exc:  # timeout or connector error: fail closed
            self._error(f"openai-agents-undenia: strict: {type(exc).__name__}")
            accepted = False
        with self._lock:
            if accepted:
                self._stats.strict_declared += 1
            else:
                self._stats.strict_refused += 1
        if not accepted:
            _log.warning(REFUSAL_MESSAGE)
            raise UndeniaStrictModeError()

    def _hook_agent(self, agent: Any, workflow: str | None) -> str:
        """The agent a hook call is declared for, chosen as for spans."""
        for source in self._agent_from:
            name = getattr(agent, "name", None) if source == "agent" else workflow
            if isinstance(name, str) and name:
                return cut(name, MAX_AGENT_NAME_BYTES)
        return cut(self._default_agent_id, MAX_AGENT_NAME_BYTES)

    def _predeclared(self, kind: object, info: SpanInfo, data: object) -> str | None:
        if not self._strict:
            return None
        if kind in _LLM_SPANS:
            return self._pending_llm.pop((info.trace_id, info.parent_id))
        if kind == "function":
            token = self._pending_tools.pop(info.span_id)
            if token is None:
                name = getattr(data, "name", None)
                token = self._pending_tools.pop((info.trace_id, cut(str(name), MAX_LABEL_BYTES)))
            return token
        return None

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
                self._retiring[id(evicted)] = evicted
        if evicted is not None:
            threading.Thread(target=self._retire, args=(evicted,), daemon=True).start()
        return client

    def _retire(self, client: Client) -> None:
        client.close(timeout=5.0)
        with self._lock:
            self._absorb_retired(client)

    def _absorb_retired(self, client: Client) -> None:
        """Move a retiring client's counters to the retired totals, once (lock held).

        Both the retiring thread and :meth:`close` may get here for the same
        client: the first one counts it.
        """
        if self._retiring.pop(id(client), None) is not None:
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
            token = self._predeclared(kind, info, data) if events else None
            if token is not None:
                events = response_only(events, token)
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
    is the agent id used when none matches; ``UNDENIA_OPENAI_AGENTS_STRICT=true``
    turns strict mode on, with ``UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT``
    seconds (default 2).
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
        strict=env.get("UNDENIA_OPENAI_AGENTS_STRICT", "").strip().lower()
        in {"1", "true", "yes", "on"},
        strict_timeout=float(env.get("UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT") or 2.0),
    )
