# SPDX-License-Identifier: Apache-2.0
"""The CrewAI event listener that declares every model call and tool use to Undenia."""

from __future__ import annotations

import atexit
import contextlib
import os
import sys
import threading
import weakref
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from crewai.events import (
    BaseEventListener,
    CrewKickoffStartedEvent,
    LLMCallCompletedEvent,
    LLMCallFailedEvent,
    LLMCallStartedEvent,
    ToolUsageErrorEvent,
    ToolUsageFinishedEvent,
    ToolUsageStartedEvent,
    crewai_event_bus,
)
from undenia.client import Client, ClientStats

from ._mapping import (
    DEFAULT_AGENT_ID,
    LOCAL_SERVER,
    Context,
    DeclaredEvent,
    get,
    llm_events,
    resolve_agent,
    server_label,
    tool_events,
)
from ._pairing import Pair, Pairer

try:  # present in every supported CrewAI version; optional so that a rename does not break us
    from crewai.events.types.mcp_events import MCPToolExecutionStartedEvent
except ImportError:  # pragma: no cover - depends on the CrewAI version
    MCPToolExecutionStartedEvent = None

try:
    from crewai.utilities.string_utils import sanitize_tool_name as _sanitize
except ImportError:  # pragma: no cover - depends on the CrewAI version

    def _sanitize(name: str) -> str:
        return name


__all__ = [
    "LLM_EVENT_MODES",
    "ConnectorStats",
    "UndeniaListener",
    "listener_from_env",
    "undenia_litellm_active",
]

ClientFactory = Callable[[str, str], Client]
LLM_EVENT_MODES = frozenset({"auto", "always", "never"})

_REGISTRY_SIZE = 4096
_LITELLM_CALLBACK_LISTS = (
    "callbacks",
    "success_callback",
    "_async_success_callback",
    "failure_callback",
    "_async_failure_callback",
)


def _crewai_version() -> str | None:
    try:
        return version("crewai")
    except Exception:
        return None


def undenia_litellm_active() -> bool:
    """True when an ``undenia-litellm`` logger is in LiteLLM's callbacks in this process."""
    litellm = sys.modules.get("litellm")
    if litellm is None:
        return False
    for attr in _LITELLM_CALLBACK_LISTS:
        try:
            callbacks = list(getattr(litellm, attr, None) or [])
        except TypeError:
            continue
        for cb in callbacks:
            if isinstance(cb, str):
                if cb.startswith("undenia_litellm"):
                    return True
            elif type(cb).__module__.split(".", 1)[0] == "undenia_litellm":
                return True
    return False


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaListener`, plus the sum of its clients' counters."""

    llm_calls_recorded: int = 0
    tool_calls_recorded: int = 0
    incomplete_pairs: int = 0
    llm_calls_left_to_litellm: int = 0
    duplicates_skipped: int = 0
    pending: int = 0
    errors: int = 0
    clients: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class _Item:
    """One side of a call, with what was resolved when it was seen."""

    event: Any
    ctx: Context
    failed: bool = False
    provider: str | None = None
    api_base: str | None = None
    server: str = LOCAL_SERVER
    tool: str | None = None


class _Lru:
    """A small bounded mapping."""

    def __init__(self, size: int = _REGISTRY_SIZE) -> None:
        self._size = size
        self._data: OrderedDict[str, Any] = OrderedDict()

    def put(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self._size:
            self._data.popitem(last=False)

    def get(self, key: str | None) -> Any:
        return None if key is None else self._data.get(key)


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if value is not None and not isinstance(value, (bool, int, float, str)):
        text = str(value)  # UUIDs
        return text or None
    return None


class UndeniaListener(BaseEventListener):  # type: ignore[misc]
    """CrewAI event listener that declares each model call and tool use to Undenia.

    Enable it once per process, before the crew runs::

        import crewai_undenia.listener  # noqa: F401  (configured from the environment)

    or explicitly::

        from crewai_undenia import UndeniaListener

        listener = UndeniaListener()

    Each model call becomes an ``llm.request`` / ``llm.response`` pair and
    each tool use an ``mcp.call`` / ``mcp.result`` pair, declared by the
    agent ``<crew name>/<agent role>``. Only hashes of messages, responses,
    tool arguments and results leave the process. A failure inside the
    connector never reaches CrewAI: it is counted in :attr:`stats` and
    passed to ``on_error``.

    ``llm_events`` decides what to do with model calls that CrewAI routes
    through LiteLLM: ``"auto"`` (default) leaves them to ``undenia-litellm``
    when its logger is registered in this process, so that they are not
    recorded twice; ``"always"`` records them anyway; ``"never"`` records
    tool uses only.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        default_agent_id: str = DEFAULT_AGENT_ID,
        llm_events: str = "auto",
        max_clients: int = 256,
        client_factory: ClientFactory | None = None,
        on_error: Callable[[str], None] | None = None,
        **client_options: Any,
    ) -> None:
        if not default_agent_id or not default_agent_id.strip():
            raise ValueError("default_agent_id must not be empty")
        if llm_events not in LLM_EVENT_MODES:
            raise ValueError(f"llm_events must be one of {', '.join(sorted(LLM_EVENT_MODES))}")
        if not 1 <= max_clients <= 100_000:
            raise ValueError("max_clients out of range")
        self._endpoint = endpoint
        self._token = token
        self._default_agent_id = default_agent_id.strip()
        self._llm_mode = llm_events
        self._max_clients = max_clients
        self._client_options = client_options
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._lock = threading.Lock()
        self._emit_lock = threading.Lock()  # keeps the two events of a pair adjacent in a queue
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._agents = _Lru()  # CrewAI agent id -> crew name
        self._tasks = _Lru()  # CrewAI task id -> explicit task name
        self._mcp_tools = _Lru()  # tool name as CrewAI reports it -> (server label, tool)
        self._llm_pairs = Pairer()
        self._tool_pairs = Pairer()
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._crewai_version = _crewai_version()
        self._active = True
        super().__init__()
        ref = weakref.ref(self)
        atexit.register(_close_at_exit, ref)

    # -- CrewAI registration ---------------------------------------------------

    def setup_listeners(self, crewai_event_bus: Any) -> None:
        # Bound methods take (source, event): CrewAI 1.14+ passes its runtime
        # state as a third argument to handlers that accept three.
        crewai_event_bus.on(CrewKickoffStartedEvent)(self._on_crew_started)
        crewai_event_bus.on(LLMCallStartedEvent)(self._on_llm_started)
        crewai_event_bus.on(LLMCallCompletedEvent)(self._on_llm_completed)
        crewai_event_bus.on(LLMCallFailedEvent)(self._on_llm_failed)
        crewai_event_bus.on(ToolUsageStartedEvent)(self._on_tool_started)
        crewai_event_bus.on(ToolUsageFinishedEvent)(self._on_tool_finished)
        crewai_event_bus.on(ToolUsageErrorEvent)(self._on_tool_error)
        if MCPToolExecutionStartedEvent is not None:
            crewai_event_bus.on(MCPToolExecutionStartedEvent)(self._on_mcp_started)

    # -- handlers (never raise) --------------------------------------------------

    def _on_crew_started(self, source: Any, event: Any) -> None:
        self._guard(self._register_crew, source, event)

    def _on_llm_started(self, source: Any, event: Any) -> None:
        self._guard(self._llm, source, event, True, False)

    def _on_llm_completed(self, source: Any, event: Any) -> None:
        self._guard(self._llm, source, event, False, False)

    def _on_llm_failed(self, source: Any, event: Any) -> None:
        self._guard(self._llm, source, event, False, True)

    def _on_tool_started(self, source: Any, event: Any) -> None:
        self._guard(self._tool, source, event, True, False)

    def _on_tool_finished(self, source: Any, event: Any) -> None:
        self._guard(self._tool, source, event, False, False)

    def _on_tool_error(self, source: Any, event: Any) -> None:
        self._guard(self._tool, source, event, False, True)

    def _on_mcp_started(self, source: Any, event: Any) -> None:
        self._guard(self._register_mcp_call, source, event)

    def _guard(self, fn: Callable[..., None], *args: Any) -> None:
        if not self._active:
            return
        try:
            fn(*args)
        except Exception as exc:
            self._error(f"crewai-undenia: {type(exc).__name__}")

    # -- public helpers ------------------------------------------------------------

    @property
    def stats(self) -> ConnectorStats:
        with self._lock:
            out = ConnectorStats(**vars(self._stats))
            clients = list(self._clients.values())
            retired = ClientStats(**vars(self._retired))
        out.duplicates_skipped = self._llm_pairs.duplicates + self._tool_pairs.duplicates
        out.pending = self._llm_pairs.pending + self._tool_pairs.pending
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
        """Wait for CrewAI's pending handlers, then until every client has sent its queue."""
        ok = True
        bus_flush = getattr(crewai_event_bus, "flush", None)
        if callable(bus_flush):
            try:
                ok = bool(bus_flush(timeout=timeout))
            except Exception as exc:
                self._error(f"crewai-undenia: flush: {type(exc).__name__}")
                ok = False
        with self._lock:
            clients = list(self._clients.values())
        results = [c.flush(timeout) for c in clients]  # flush every client, even after a timeout
        return ok and all(results)

    def close(self, timeout: float = 5.0) -> bool:
        """Declare calls still waiting for their other half, flush and close every client.

        The listener stays registered and keeps recording afterwards (new
        clients are created); use :meth:`disable` to stop it.
        """
        bus_flush = getattr(crewai_event_bus, "flush", None)
        if callable(bus_flush):
            with contextlib.suppress(Exception):
                bus_flush(timeout=timeout)
        self._guard(self._emit_llm, self._llm_pairs.drain())
        self._guard(self._emit_tools, self._tool_pairs.drain())
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        results = [c.close(timeout) for c in clients]
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
        return all(results)

    def disable(self) -> None:
        """Stop recording. CrewAI keeps calling the handlers, which return at once."""
        self._active = False

    def enable(self) -> None:
        """Start recording again after :meth:`disable`."""
        self._active = True

    # -- identity --------------------------------------------------------------------

    def _register_crew(self, source: Any, event: Any) -> None:
        crew_name = _text(get(event, "crew_name")) or _text(get(source, "name"))
        agents = list(get(source, "agents") or [])
        manager = get(source, "manager_agent")
        if manager is not None:
            agents.append(manager)
        with self._lock:
            for agent in agents:
                agent_id = _text(get(agent, "id"))
                if agent_id and crew_name:
                    self._agents.put(agent_id, crew_name)
            for task in get(source, "tasks") or []:
                task_id = _text(get(task, "id"))
                name = _text(get(task, "name"))
                if task_id and name:
                    self._tasks.put(task_id, name)
        for agent in agents:
            self._register_tools(get(agent, "tools") or [])

    def _context(self, event: Any) -> Context:
        agent = get(event, "agent")
        crewai_agent_id = _text(get(event, "agent_id")) or _text(get(agent, "id"))
        role = _text(get(event, "agent_role")) or _text(get(agent, "role"))
        task_id = _text(get(event, "task_id"))
        with self._lock:
            crew = self._agents.get(crewai_agent_id)
            task = self._tasks.get(task_id)
        if crew is None and agent is not None:
            crew = _text(get(get(agent, "crew"), "name"))
        agent_id, agent_name = resolve_agent(crew, role, self._default_agent_id)
        return Context(agent_id, agent_name, crewai_agent_id, task_id, task)

    # -- tools: MCP or local -----------------------------------------------------------

    def _register_tools(self, tools: Iterable[Any]) -> None:
        for tool in tools:
            info = _mcp_info(tool)
            if info is None:
                continue
            for name in _names(tool):
                with self._lock:
                    self._mcp_tools.put(name, info)

    def _register_mcp_call(self, source: Any, event: Any) -> None:
        server = _text(get(event, "server_name"))
        tool = _text(get(event, "tool_name"))
        if not server or not tool:
            return
        prefixed = f"{server}_{tool}"
        info = (server_label(server), tool)
        with self._lock:
            self._mcp_tools.put(prefixed, info)
            self._mcp_tools.put(_sanitize(prefixed), info)

    def _tool_identity(self, source: Any, event: Any) -> tuple[str, str | None]:
        name = _text(get(event, "tool_name"))
        if name:
            for holder in (source, get(event, "agent")):
                for attr in ("original_tools", "tools"):
                    try:
                        tools = list(get(holder, attr) or [])
                    except TypeError:
                        continue
                    for tool in tools:
                        info = _mcp_info(tool)
                        if info is not None and name in _names(tool):
                            return info
            with self._lock:
                known = self._mcp_tools.get(name)
            if known is not None:
                server, tool_name = known
                return str(server), str(tool_name)
        return LOCAL_SERVER, name

    # -- recording -----------------------------------------------------------------------

    def _skip_llm(self, source: Any) -> bool:
        if self._llm_mode == "always":
            return False
        if self._llm_mode == "never":
            return True
        return bool(get(source, "is_litellm")) and undenia_litellm_active()

    def _llm(self, source: Any, event: Any, is_start: bool, failed: bool) -> None:
        if self._skip_llm(source):
            if is_start:
                with self._lock:
                    self._stats.llm_calls_left_to_litellm += 1
            return
        item = _Item(
            event,
            self._context(event),
            failed=failed,
            provider=_text(get(source, "provider")),
            api_base=_text(get(source, "base_url")) or _text(get(source, "api_base")),
        )
        call_id = _text(get(event, "call_id"))
        if is_start:
            key: Hashable = ("llm", call_id or _text(get(event, "event_id")))
            self._emit_llm(self._llm_pairs.add_start(key, item))
            return
        other = call_id or _text(get(event, "started_event_id"))
        if other is None:
            self._emit_llm([(None, item)])
            return
        self._emit_llm(self._llm_pairs.add_end(("llm", other), item))

    def _tool(self, source: Any, event: Any, is_start: bool, failed: bool) -> None:
        server, tool = self._tool_identity(source, event)
        item = _Item(event, self._context(event), failed=failed, server=server, tool=tool)
        if is_start:
            key: Hashable = ("tool", _text(get(event, "event_id")))
            self._emit_tools(self._tool_pairs.add_start(key, item))
            return
        started = _text(get(event, "started_event_id"))
        if started is None:
            self._emit_tools([(None, item)])
            return
        self._emit_tools(self._tool_pairs.add_end(("tool", started), item))

    def _emit_llm(self, pairs: list[Pair]) -> None:
        for start, end in pairs:
            first: _Item = start or end
            events = llm_events(
                start.event if start else None,
                end.event if end else None,
                ctx=first.ctx,
                provider=first.provider,
                api_base=first.api_base,
                failed=bool(end and end.failed),
                crewai_version=self._crewai_version,
            )
            self._declare(
                first.ctx, events, llm=True, complete=start is not None and end is not None
            )

    def _emit_tools(self, pairs: list[Pair]) -> None:
        for start, end in pairs:
            first: _Item = start or end
            events = tool_events(
                start.event if start else None,
                end.event if end else None,
                ctx=first.ctx,
                server=first.server,
                tool=first.tool,
                failed=bool(end and end.failed),
                crewai_version=self._crewai_version,
            )
            self._declare(
                first.ctx, events, llm=False, complete=start is not None and end is not None
            )

    def _declare(
        self, ctx: Context, events: list[DeclaredEvent], *, llm: bool, complete: bool
    ) -> None:
        dropped = self._dropped_so_far()
        client = self._client(ctx.agent_id, ctx.agent_name)
        with self._emit_lock:
            for event in events:
                if dropped:
                    # Chained with the event: a reader sees that earlier events
                    # of this process never reached Undenia.
                    event.data["connector_dropped"] = dropped
                client.emit(event.kind, event.data)
        with self._lock:
            if llm:
                self._stats.llm_calls_recorded += 1
            else:
                self._stats.tool_calls_recorded += 1
            if not complete:
                self._stats.incomplete_pairs += 1

    # -- clients ----------------------------------------------------------------------------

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

    def _error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break CrewAI.
            with contextlib.suppress(Exception):
                self._on_error(message)


def _mcp_info(tool: Any) -> tuple[str, str] | None:
    """``(server label, tool name on the server)`` for CrewAI's MCP tools, else ``None``."""
    for candidate in (tool, get(tool, "_original_tool")):
        server = _text(get(candidate, "server_name"))
        if server:
            name = (
                _text(get(candidate, "original_tool_name"))
                or _text(get(candidate, "name"))
                or "unknown"
            )
            return server_label(server), name
    return None


def _names(tool: Any) -> set[str]:
    """The names under which CrewAI may report a tool in its events."""
    names: set[str] = set()
    for candidate in (tool, get(tool, "_original_tool")):
        name = _text(get(candidate, "name"))
        if name:
            names.add(name)
            with contextlib.suppress(Exception):
                names.add(_sanitize(name))
    return names


def _close_at_exit(ref: weakref.ReferenceType[UndeniaListener]) -> None:  # pragma: no cover
    listener = ref()
    if listener is not None:
        with contextlib.suppress(Exception):
            listener.close(timeout=2.0)


def listener_from_env(environ: Mapping[str, str] | None = None) -> UndeniaListener:
    """Build and register a listener from environment variables.

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` are read by the SDK client;
    ``UNDENIA_CREWAI_DEFAULT_AGENT`` is the prefix used for agents outside a
    crew (default ``crewai``); ``UNDENIA_CREWAI_LLM_EVENTS`` is ``auto``,
    ``always`` or ``never``.
    """
    env = os.environ if environ is None else environ
    return UndeniaListener(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        default_agent_id=env.get("UNDENIA_CREWAI_DEFAULT_AGENT") or DEFAULT_AGENT_ID,
        llm_events=(env.get("UNDENIA_CREWAI_LLM_EVENTS") or "auto").strip().lower(),
    )
