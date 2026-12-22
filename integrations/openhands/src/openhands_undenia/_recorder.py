# SPDX-License-Identifier: Apache-2.0
"""The conversation callback that declares actions and observations to Undenia."""

from __future__ import annotations

import concurrent.futures
import contextlib
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from undenia.client import Client, ClientStats

from ._mapping import (
    ACP_FINAL,
    ACP_KIND,
    ACTION_KINDS,
    DEFAULT_AGENT_ID,
    EVENT_FIELDS,
    MAX_AGENT_ID_BYTES,
    DeclaredEvent,
    PendingCall,
    agent_name_for,
    build_events,
    cut,
    is_mcp_event,
    mcp_route,
)

__all__ = [
    "STRICT_EXEMPT",
    "STRICT_REFUSAL",
    "ConversationCallback",
    "Recorder",
    "RecorderStats",
    "current_session_id",
    "mcp_server_names",
]

#: Tools strict mode lets through without waiting: they act on nothing outside
#: the conversation (ending it, thinking aloud). Blocking ``finish`` would only
#: make the agent ask again. They are still recorded, through the queue.
STRICT_EXEMPT = frozenset({"finish", "think"})

#: What the model is told when strict mode blocks an action.
STRICT_REFUSAL = (
    "Undenia could not record this tool call (strict mode), so it was not run. "
    "Check that the Undenia sensor or gateway is reachable."
)

ClientFactory = Callable[[str, str], Client]

_PENDING = 4096
_SEEN = 8192


def openhands_version() -> str | None:
    try:
        return version("openhands-sdk")
    except Exception:
        return None


def current_session_id() -> str | None:
    """The conversation id OpenHands attaches to the LLM call running in this context."""
    try:
        from openhands.sdk.llm.call_context import (  # noqa: PLC0415 - optional, lazy
            resolve_llm_call_context,
        )

        session = resolve_llm_call_context(None).session_id
    except Exception:
        return None
    return session if isinstance(session, str) and session else None


def to_jsonable(event: object) -> Mapping[str, Any] | None:
    """JSON form of the members of an OpenHands event that the mapping reads."""
    if isinstance(event, Mapping):
        return event
    dump = getattr(event, "model_dump", None)
    if not callable(dump):
        return None
    fields = getattr(type(event), "model_fields", None)
    include = set(EVENT_FIELDS) & set(fields) if isinstance(fields, Mapping) else None
    out = dump(mode="json", include=include)
    if isinstance(out, Mapping) and "kind" not in out:
        # `kind` is the discriminator OpenHands adds when serializing; older
        # releases may not list it as a field.
        out = {**out, "kind": type(event).__name__}
    return out if isinstance(out, Mapping) else None


def mcp_server_names(config: object) -> list[str]:
    """Names of the MCP servers of an agent's ``mcp_config``.

    Accepts the server map (``{"name": {...}}``) and the MCP JSON form
    (``{"mcpServers": {"name": {...}}}``) of older releases.
    """
    if not isinstance(config, Mapping):
        return []
    inner = config.get("mcpServers")
    if isinstance(inner, Mapping) and len(config) == 1:
        config = inner
    return [name for name in config if isinstance(name, str) and name]


def _route(data: Mapping[str, Any], agent: object) -> tuple[str, str] | None:
    """``(server, tool)`` of an MCP action, from the agent's MCP configuration."""
    tool = data.get("tool_name")
    if agent is None or not isinstance(tool, str) or not is_mcp_event(data):
        return None
    servers = mcp_server_names(getattr(agent, "mcp_config", None))
    server_tool: str | None = None
    try:
        # Raises until the agent has started its tools: the names alone then.
        tools = agent.tools_map  # type: ignore[attr-defined]
        name = getattr(getattr(tools.get(tool), "executor", None), "server_tool_name", None)
        server_tool = name if isinstance(name, str) and name else None
    except Exception:
        server_tool = None
    return mcp_route(tool, servers, server_tool)


def _state_of(conversation: object) -> Any:
    """The conversation state, when it can block actions (as PreToolUse hooks do)."""
    state = getattr(conversation, "state", None)
    return state if callable(getattr(state, "block_action", None)) else None


@dataclass
class RecorderStats:
    """Counters of a :class:`Recorder`, plus the sum of its clients' counters."""

    events_recorded: int = 0
    events_ignored: int = 0
    duplicates_skipped: int = 0
    errors: int = 0
    #: Strict mode: actions declared before they ran, actions blocked, and
    #: actions that ran unchecked because the conversation was not attached.
    strict_declared: int = 0
    strict_refused: int = 0
    strict_unenforced: int = 0
    #: ACP tool call updates before the final state (not declared).
    acp_updates: int = 0
    clients: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


class Recorder:
    """Declares the actions and observations of OpenHands conversations to Undenia.

    Usually created by :func:`openhands_undenia.instrument`. Use
    :meth:`for_conversation` to get the callback of one conversation. A
    failure inside the recorder never reaches OpenHands: it is counted in
    :attr:`stats` and passed to ``on_error``.

    With ``strict=True``, each action is declared before it runs and waits up
    to ``strict_timeout`` seconds for the sensor or the gateway to accept it;
    if it is not accepted, the action is blocked the way an OpenHands
    ``PreToolUse`` hook blocks one (``ConversationState.block_action``), and
    the agent gets :data:`STRICT_REFUSAL` instead of a result. Tools in
    ``strict_exempt`` (default :data:`STRICT_EXEMPT`: ``finish``, ``think``)
    are not gated.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        agent_id: str | None = None,
        max_clients: int = 256,
        strict: bool = False,
        strict_timeout: float = 2.0,
        strict_exempt: Iterable[str] = STRICT_EXEMPT,
        client_factory: ClientFactory | None = None,
        on_error: Callable[[str], None] | None = None,
        **client_options: Any,
    ) -> None:
        if agent_id is not None and not agent_id.strip():
            raise ValueError("agent_id must not be empty")
        if not 1 <= max_clients <= 100_000:
            raise ValueError("max_clients out of range")
        if not 0 < strict_timeout <= 60:
            raise ValueError("strict_timeout out of range")
        self._strict = strict
        self._strict_timeout = strict_timeout
        self._strict_exempt = frozenset(strict_exempt)
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._endpoint = endpoint
        self._token = token
        self._agent_id = cut(agent_id.strip(), MAX_AGENT_ID_BYTES) if agent_id else None
        self._max_clients = max_clients
        self._client_options = client_options
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        # Keyed by action event id and by tool call id: an AgentErrorEvent
        # may name only the tool call.
        self._pending: OrderedDict[str, tuple[PendingCall, str]] = OrderedDict()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._names: OrderedDict[str, str] = OrderedDict()
        self._stats = RecorderStats()
        self._retired = ClientStats()
        self._version = openhands_version()
        #: The LiteLLM logger that records the model calls, set by ``instrument()``.
        self.llm_logger: Any = None

    # -- identity ----------------------------------------------------------------

    def identity(
        self, conversation_id: str | None, agent_class: str | None = None
    ) -> tuple[str, str]:
        """``(agent_id, agent_name)`` claimed for a conversation."""
        if self._agent_id:
            agent_id = self._agent_id
        elif conversation_id:
            agent_id = cut(conversation_id, MAX_AGENT_ID_BYTES)
        else:
            agent_id = DEFAULT_AGENT_ID
        if agent_class is None:
            with self._lock:
                known = self._names.get(agent_id)
            if known is not None:
                return agent_id, known
        name = agent_name_for(agent_class)
        if agent_class is not None:
            self.remember_name(agent_id, name)
        return agent_id, name

    def remember_name(self, agent_id: str, name: str) -> None:
        with self._lock:
            self._names[agent_id] = name
            self._names.move_to_end(agent_id)
            if len(self._names) > self._max_clients * 4:
                self._names.popitem(last=False)

    def name_of(self, agent_id: str) -> str | None:
        with self._lock:
            return self._names.get(agent_id)

    # -- callbacks ---------------------------------------------------------------

    def for_conversation(
        self, conversation_id: object = None, agent: object = None
    ) -> ConversationCallback:
        """The callback to pass in ``Conversation(callbacks=[...])``.

        ``conversation_id`` is the id given to the conversation (or set later
        with :meth:`ConversationCallback.bind`); ``agent`` is the agent object
        or its class name.
        """
        callback = ConversationCallback(self)
        callback.bind(conversation_id, agent)
        return callback

    @property
    def strict(self) -> bool:
        return self._strict

    def record(
        self,
        event: object,
        conversation_id: str | None,
        agent_class: str | None,
        *,
        conversation: object = None,
        agent: object = None,
    ) -> None:
        """Declare one OpenHands event. Never raises.

        ``conversation`` (the OpenHands conversation) lets strict mode block
        an action; ``agent`` (else the conversation's) gives the MCP server
        names.
        """
        try:
            data = to_jsonable(event)
            if data is None:
                with self._lock:
                    self._stats.events_ignored += 1
                return
            event_id = data.get("id")
            if isinstance(event_id, str) and not self._first_time(event_id):
                return
            if data.get("kind") == ACP_KIND:
                self._record_acp(data, conversation_id, agent_class)
                return
            pending = self._take_pending(
                conversation_id, data.get("action_id"), data.get("tool_call_id")
            )
            route = None
            if pending is None:
                route = _route(data, getattr(conversation, "agent", None) or agent)
            events, new_pending = build_events(
                data,
                conversation_id=conversation_id,
                agent_class=agent_class,
                openhands_version=self._version,
                pending=pending,
                route=route,
            )
            if not events:
                with self._lock:
                    self._stats.events_ignored += 1
                return
            if new_pending is not None:
                self._keep_pending(conversation_id, event_id, data.get("tool_call_id"), new_pending)
            strict = (
                self._strict
                and data.get("kind") in ACTION_KINDS
                and isinstance(data.get("action"), Mapping)
                and isinstance(event_id, str)
                and data.get("tool_name") not in self._strict_exempt
            )
            if strict and self._declare_strict(
                events, str(event_id), conversation, conversation_id, agent_class
            ):
                return
            self._emit(events, conversation_id, agent_class)
        except Exception as exc:
            self.error(f"openhands-undenia: {type(exc).__name__}")

    def _emit(
        self, events: list[DeclaredEvent], conversation_id: str | None, agent_class: str | None
    ) -> None:
        agent_id, agent_name = self.identity(conversation_id, agent_class)
        dropped = self._dropped_so_far()
        client = self._client(agent_id, agent_name)
        for declared in events:
            if dropped:
                # Chained with the event: a reader sees that earlier events
                # of this process never reached Undenia.
                declared.data["connector_dropped"] = dropped
            client.emit(declared.kind, declared.data)
        with self._lock:
            self._stats.events_recorded += 1

    def _record_acp(
        self, data: Mapping[str, Any], conversation_id: str | None, agent_class: str | None
    ) -> None:
        call_id = data.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id:
            with self._lock:
                self._stats.events_ignored += 1
            return
        key = f"{conversation_id or ''}|acp:{call_id}"
        if data.get("status") not in ACP_FINAL:
            _, started = build_events(data)
            with self._lock:
                self._stats.acp_updates += 1
                if started is not None and key not in self._pending:
                    self._pending[key] = (started, "")
                    while len(self._pending) > _PENDING:
                        self._pending.popitem(last=False)
            return
        if not self._first_time(f"{key}|final"):
            return
        with self._lock:
            found = self._pending.pop(key, None)
        events, _ = build_events(
            data,
            conversation_id=conversation_id,
            agent_class=agent_class,
            openhands_version=self._version,
            pending=found[0] if found is not None else None,
        )
        self._emit(events, conversation_id, agent_class)

    def _declare_strict(
        self,
        events: list[DeclaredEvent],
        event_id: str,
        conversation: object,
        conversation_id: str | None,
        agent_class: str | None,
    ) -> bool:
        """Strict mode for one action. True when the action's event was handled here."""
        state = _state_of(conversation)
        if state is None:
            with self._lock:
                self._stats.strict_unenforced += 1
            self.error(
                "openhands-undenia: strict mode cannot block this action: attach the "
                "callback to its conversation (callback.attach(conversation))"
            )
            return False
        blocked = getattr(state, "blocked_actions", None)
        if isinstance(blocked, Mapping) and event_id in blocked:
            # Another PreToolUse hook already blocked it: it will not run.
            return False
        agent_id, agent_name = self.identity(conversation_id, agent_class)
        dropped = self._dropped_so_far()
        client = self._client(agent_id, agent_name)
        declared = events[0]
        declared.data["declared_before_call"] = True
        if dropped:
            declared.data["connector_dropped"] = dropped
        try:
            accepted = self._send_now(client, declared)
        except Exception as exc:  # timeout or transport error: fail closed
            self.error(f"openhands-undenia: strict: {type(exc).__name__}")
            accepted = False
        if accepted:
            with self._lock:
                self._stats.strict_declared += 1
                self._stats.events_recorded += 1
            return True
        state.block_action(event_id, STRICT_REFUSAL)
        with self._lock:
            self._stats.strict_refused += 1
        return True

    def _send_now(self, client: Client, declared: DeclaredEvent) -> bool:
        with self._lock:
            if self._executor is None:
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=4, thread_name_prefix="openhands-undenia-strict"
                )
            executor = self._executor
        future = executor.submit(client.send_now, declared.kind, declared.data)
        return bool(future.result(timeout=self._strict_timeout))

    # -- public helpers ----------------------------------------------------------

    @property
    def stats(self) -> RecorderStats:
        with self._lock:
            out = RecorderStats(**vars(self._stats))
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
        results = [c.flush(timeout) for c in clients]
        if self.llm_logger is not None:
            results.append(bool(self.llm_logger.flush(timeout)))
        return all(results)

    def close(self, timeout: float = 5.0) -> bool:
        """Flush and close every client. The recorder can still be used afterwards."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False)
        results = [c.close(timeout) for c in clients]
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
        if self.llm_logger is not None:
            results.append(bool(self.llm_logger.close(timeout)))
        return all(results)

    def error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break OpenHands.
            with contextlib.suppress(Exception):
                self._on_error(message)

    # -- internals ---------------------------------------------------------------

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

    def _first_time(self, event_id: str) -> bool:
        with self._lock:
            if event_id in self._seen:
                self._stats.duplicates_skipped += 1
                return False
            self._seen[event_id] = None
            if len(self._seen) > _SEEN:
                self._seen.popitem(last=False)
        return True

    @staticmethod
    def _keys(conversation_id: str | None, event_id: object, call_id: object) -> list[str]:
        scope = conversation_id or ""
        return [
            f"{scope}|event:{event_id}" if isinstance(event_id, str) else "",
            f"{scope}|call:{call_id}" if isinstance(call_id, str) and call_id else "",
        ]

    def _keep_pending(
        self, conversation_id: str | None, event_id: object, call_id: object, pending: PendingCall
    ) -> None:
        keys = self._keys(conversation_id, event_id, call_id)
        with self._lock:
            for key, other in ((keys[0], keys[1]), (keys[1], keys[0])):
                if key:
                    self._pending[key] = (pending, other)
            while len(self._pending) > _PENDING:
                self._pending.popitem(last=False)

    def _take_pending(
        self, conversation_id: str | None, action_id: object, call_id: object
    ) -> PendingCall | None:
        with self._lock:
            for key in self._keys(conversation_id, action_id, call_id):
                found = self._pending.pop(key, None) if key else None
                if found is not None:
                    pending, other = found
                    if other:
                        self._pending.pop(other, None)
                    return pending
        return None

    def _dropped_so_far(self) -> int:
        s = self.stats
        return s.dropped_queue_full + s.dropped_after_retries + s.rejected


def _class_name(agent: object) -> str | None:
    if agent is None:
        return None
    if isinstance(agent, str):
        return agent or None
    return type(agent).__name__


class ConversationCallback:
    """``Callable[[Event], None]`` for one conversation, as OpenHands expects."""

    def __init__(self, recorder: Recorder) -> None:
        self._recorder = recorder
        self._conversation_id: str | None = None
        self._agent_class: str | None = None
        self._agent: object = None
        self._conversation: object = None

    @property
    def conversation_id(self) -> str | None:
        return self._conversation_id

    def bind(self, conversation_id: object = None, agent: object = None) -> None:
        """Set the conversation id (any object, used as ``str``) and the agent."""
        if conversation_id is not None and str(conversation_id):
            self._conversation_id = str(conversation_id)
        name = _class_name(agent)
        if name is not None:
            self._agent_class = name
        if agent is not None and not isinstance(agent, str):
            self._agent = agent
        if self._conversation_id is not None:
            # Called for its side effect: the agent name is remembered for the
            # model calls of this conversation, which the LiteLLM logger records.
            self._recorder.identity(self._conversation_id, self._agent_class)

    def attach(self, conversation: object) -> None:
        """Attach the OpenHands conversation this callback was given to.

        ``instrument()`` does it for you. When you pass the callback yourself,
        call it once the conversation exists: strict mode needs the
        conversation to block an action, and MCP server names are read from
        its agent.
        """
        self._conversation = conversation
        self.bind(getattr(conversation, "id", None), getattr(conversation, "agent", None))

    def __call__(self, event: object) -> None:
        try:
            conversation_id = self._conversation_id or current_session_id()
            self._recorder.record(
                event,
                conversation_id,
                self._agent_class,
                conversation=self._conversation,
                agent=self._agent,
            )
        except Exception as exc:  # pragma: no cover - record() never raises
            self._recorder.error(f"openhands-undenia: {type(exc).__name__}")
