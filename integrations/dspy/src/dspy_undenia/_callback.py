# SPDX-License-Identifier: Apache-2.0
"""The DSPy callback that declares every language model call and tool call to Undenia."""

from __future__ import annotations

import contextlib
import datetime as _dt
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

import dspy
from dspy.utils import callback as _dspy_callback
from dspy.utils.callback import ACTIVE_CALL_ID, BaseCallback
from undenia.client import Client, ClientStats

from ._mapping import (
    DEFAULT_AGENT_ID,
    MAX_AGENT_ID_BYTES,
    MAX_AGENT_NAME_BYTES,
    CallRecord,
    DeclaredEvent,
    cut,
    llm_events,
    request_body,
    to_jsonable,
    tool_events,
)

__all__ = ["ConnectorStats", "UndeniaCallback", "disable", "enable"]

ClientFactory = Callable[[str, str], Client]

# Bound on the calls in progress that the callback remembers.
_MAX_CALLS = 100_000
_LLM, _TOOL, _CODE_TOOL, _MODULE = "llm", "tool", "code_tool", "module"


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaCallback`, plus the sum of its clients' counters."""

    calls_recorded: int = 0
    errors: int = 0
    clients: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


@dataclass
class _Call:
    kind: str
    record: CallRecord
    program: str | None = None  # class of the outermost module
    inner_tool: bool = False


def _dspy_version() -> str | None:
    try:
        return version("dspy")
    except Exception:
        return None


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)


class UndeniaCallback(BaseCallback):  # type: ignore[misc]
    """DSPy callback that declares language model calls and tool calls to Undenia.

    ::

        import dspy_undenia

        dspy_undenia.enable()

    or, next to other callbacks::

        dspy.configure(lm=lm, callbacks=[UndeniaCallback()])

    Only hashes of prompts, answers, tool arguments and results leave the
    process. A failure inside the callback never reaches the program: it is
    counted in :attr:`stats` and passed to ``on_error``.

    ``models=False`` records the tools only, for a program whose model calls
    another connector already records.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        agent_id: str | None = None,
        models: bool = True,
        max_clients: int = 256,
        client_factory: ClientFactory | None = None,
        on_error: Callable[[str], None] | None = None,
        **client_options: Any,
    ) -> None:
        if agent_id is not None and not agent_id.strip():
            raise ValueError("agent_id must not be empty")
        if not 1 <= max_clients <= 100_000:
            raise ValueError("max_clients out of range")
        self._endpoint = endpoint
        self._token = token
        self._agent_id = agent_id
        self._models = models
        self._max_clients = max_clients
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._client_options = client_options
        self._version = _dspy_version()
        self._lock = threading.Lock()
        self._calls: OrderedDict[str, _Call] = OrderedDict()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._stats = ConnectorStats()
        self._retired = ClientStats()

    def __deepcopy__(self, memo: dict[int, Any]) -> UndeniaCallback:
        # DSPy's optimizers copy programs, with the callbacks of their parts:
        # the copies report to the same place.
        return self

    # -- BaseCallback -------------------------------------------------------------------

    def on_module_start(self, call_id: str, instance: Any, inputs: dict[str, Any]) -> None:
        self._start(_MODULE, call_id, instance, {})

    def on_module_end(
        self, call_id: str, outputs: Any | None, exception: BaseException | None = None
    ) -> None:
        self._end(call_id, None, exception)

    def on_lm_start(self, call_id: str, instance: Any, inputs: dict[str, Any]) -> None:
        self._start(_LLM, call_id, instance, inputs)

    def on_lm_end(
        self, call_id: str, outputs: Any | None, exception: BaseException | None = None
    ) -> None:
        self._end(call_id, outputs, exception)

    def on_tool_start(self, call_id: str, instance: Any, inputs: dict[str, Any]) -> None:
        self._start(_TOOL, call_id, instance, inputs)

    def on_tool_end(
        self, call_id: str, outputs: Any | None, exception: BaseException | None = None
    ) -> None:
        self._end(call_id, outputs, exception)

    def on_interpreter_tool_call_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(_CODE_TOOL, call_id, instance, inputs)

    def on_interpreter_tool_call_end(
        self, call_id: str, outputs: Any | None, exception: BaseException | None = None
    ) -> None:
        self._end(call_id, outputs, exception)

    # -- public helpers -----------------------------------------------------------------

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
        """Send what is queued and close the clients. The callback can still be used afterwards."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        done = [self._retire(c, timeout) for c in clients]
        return all(done)

    # -- calls ----------------------------------------------------------------------------

    def _start(self, kind: str, call_id: str, instance: Any, inputs: Mapping[str, Any]) -> None:
        try:
            parent_id = ACTIVE_CALL_ID.get()
            name = type(instance).__name__
            if kind == _LLM:
                # Taken now: a program can go on changing its messages.
                inputs = to_jsonable(request_body(inputs))
            elif kind != _MODULE:
                inputs = to_jsonable(inputs)
            record = CallRecord(
                call_id=call_id,
                trace_id=call_id,
                parent_id=parent_id,
                module=name if kind == _MODULE else None,
                instance=None if kind == _MODULE else instance,
                inputs=inputs,
                started_at=_now(),
            )
            call = _Call(kind, record, program=name if kind == _MODULE else None)
            with self._lock:
                parent = self._calls.get(parent_id) if parent_id else None
                if parent is not None:
                    record.trace_id = parent.record.trace_id
                    record.module = record.module or parent.record.module
                    call.program = parent.program or call.program
                    if kind == _TOOL:
                        parent.inner_tool = True
                self._calls[call_id] = call
                while len(self._calls) > _MAX_CALLS:
                    self._calls.popitem(last=False)
        except Exception as exc:
            self._error(f"dspy-undenia: {type(exc).__name__}")

    def _end(self, call_id: str, outputs: Any, error: BaseException | None) -> None:
        try:
            with self._lock:
                call = self._calls.pop(call_id, None)
            if call is None or call.kind == _MODULE:
                return
            if call.kind == _CODE_TOOL and call.inner_tool:
                return  # the tool is a dspy.Tool, which has its own call
            call.record.outputs = outputs
            call.record.error = error
            call.record.ended_at = _now()
            self._emit(call)
        except Exception as exc:
            self._error(f"dspy-undenia: {type(exc).__name__}")

    def _emit(self, call: _Call) -> None:
        events: list[DeclaredEvent] = []
        if call.kind != _LLM:
            events = tool_events(call.record, dspy_version=self._version)
        elif self._models:
            events = llm_events(call.record, dspy_version=self._version)
        if not events:
            return
        client = self._client_for(self._agent_id or call.program or DEFAULT_AGENT_ID)
        s = self.stats
        dropped = s.dropped_queue_full + s.dropped_after_retries + s.rejected
        for event in events:
            if dropped:
                # Chained with the event: a reader sees that earlier events of
                # this process never reached Undenia.
                event.data["connector_dropped"] = dropped
            client.emit(event.kind, event.data)
        with self._lock:
            self._stats.calls_recorded += 1

    # -- clients ------------------------------------------------------------------------

    def _client_for(self, name: str) -> Client:
        """The client of an agent. Beyond ``max_clients``, the oldest one is closed."""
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

    def _error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break the program.
            with contextlib.suppress(Exception):
                self._on_error(message)


def _others() -> list[Any]:
    """The callbacks set with ``dspy.configure``, without this connector's."""
    return [c for c in dspy.settings.get("callbacks", []) if not isinstance(c, UndeniaCallback)]


def disable() -> None:
    """Remove the connector and send what is still queued."""
    registered = getattr(_dspy_callback, "_REGISTERED_CALLBACKS", ())
    configured = dspy.settings.get("callbacks", [])
    mine = {id(c): c for c in [*registered, *configured] if isinstance(c, UndeniaCallback)}
    for callback in registered:
        if isinstance(callback, UndeniaCallback):
            _dspy_callback.unregister_callback(callback)
    if any(isinstance(c, UndeniaCallback) for c in configured):
        dspy.configure(callbacks=_others())
    for callback in mine.values():
        callback.close()


def enable(
    endpoint: str | None = None, *, environ: Mapping[str, str] | None = None, **options: Any
) -> UndeniaCallback:
    """Turn the connector on for the whole process, next to the callbacks already there.

    Left out, the settings come from the environment: ``UNDENIA_ENDPOINT``,
    ``UNDENIA_TOKEN`` and ``UNDENIA_DSPY_AGENT_ID``. Called again, it replaces
    the previous connector.
    """
    env = os.environ if environ is None else environ
    options.setdefault("token", env.get("UNDENIA_TOKEN") or None)
    options.setdefault("agent_id", env.get("UNDENIA_DSPY_AGENT_ID", "").strip() or None)
    callback = UndeniaCallback(endpoint or env.get("UNDENIA_ENDPOINT") or None, **options)
    disable()
    register = getattr(_dspy_callback, "register_callback", None)
    if register is not None:
        # A later dspy.configure(callbacks=...) or dspy.context cannot drop it.
        register(callback)
    else:
        dspy.configure(callbacks=[*_others(), callback])
    return callback
