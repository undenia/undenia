# SPDX-License-Identifier: Apache-2.0
"""The LangChain callback handler that declares every model and tool call to Undenia."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from undenia.client import Client, ClientStats

from ._mapping import (
    AGENT_SOURCES,
    DEFAULT_AGENT_ID,
    DEFAULT_AGENT_SOURCES,
    DeclaredEvent,
    RunContext,
    cut,
    error_name,
    hash_value,
    llm_model,
    llm_provider,
    request_body,
    resolve_agent,
    response_body,
    response_id,
    run_extra,
    token_usage,
    tool_args,
    tool_name,
    tool_result,
    tool_server,
)

__all__ = [
    "ConnectorStats",
    "UndeniaCallbackHandler",
    "UndeniaUnavailableError",
    "handler_from_env",
]

ClientFactory = Callable[[str, str], Client]

# Bounds of the in-memory maps: a run that never ends (a crashed thread, a
# cancelled task LangChain did not report) must not grow them forever.
MAX_PENDING = 10_000
MAX_CHAINS = 20_000
MAX_PARENT_WALK = 64
_NODE_TAG = "graph:step:"


def _langchain_version() -> str | None:
    try:
        return version("langchain-core")
    except Exception:  # pragma: no cover - always installed with this package
        return None


class UndeniaUnavailableError(RuntimeError):
    """Strict mode: Undenia did not accept the declaration, so the call was not made."""

    def __init__(self) -> None:
        super().__init__("Undenia could not record this call (strict mode): the call was not made.")


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaCallbackHandler`, plus the sum of its clients' counters."""

    llm_calls: int = 0
    tool_calls: int = 0
    unmatched_ends: int = 0
    pending_evicted: int = 0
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
class _Pending:
    kind: str  # "llm" or "tool"
    client: Client
    base: dict[str, Any]
    started: float
    args_sha256: str = ""
    streamed: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Chain:
    name: str | None
    parent: str | None
    is_node: bool
    is_graph: bool = False


class UndeniaCallbackHandler(BaseCallbackHandler):
    """LangChain / LangGraph callback handler that declares each model and tool call to Undenia.

    ::

        from langchain_undenia import UndeniaCallbackHandler

        handler = UndeniaCallbackHandler()  # local sensor, or UNDENIA_ENDPOINT
        graph.invoke(inputs, config={"callbacks": [handler]})

    Chat model and LLM runs become ``llm.request`` (at start) and
    ``llm.response`` (at end or error); tool runs become ``mcp.call`` and
    ``mcp.result``. Only hashes of messages, prompts, generations, tool
    arguments and results leave the process. A failure inside the handler
    never reaches LangChain: it is counted in :attr:`stats` and passed to
    ``on_error``.

    ``client_or_endpoint`` is an endpoint (``unix://``, ``pipe://``,
    ``https://``), or an SDK :class:`~undenia.client.Client`; with a client,
    every event is declared under that client's agent and ``agent_from`` is
    not used.

    With ``strict=True``, each model and tool call is declared before it
    starts with :meth:`Client.send_now`, and :class:`UndeniaUnavailableError`
    is raised (so the call is not made) when Undenia does not accept it.
    """

    # Cheap and thread-safe: run in the caller's thread or event loop rather
    # than in an executor, so events keep their order.
    run_inline = True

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
        strict: bool = False,
        **client_options: Any,
    ) -> None:
        super().__init__()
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
        self._strict = strict
        # LangChain re-raises a handler's exception only when `raise_error`
        # is set: strict mode needs it to stop the call. Every other error is
        # caught inside the handler.
        self.raise_error = strict
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._pending: OrderedDict[str, _Pending] = OrderedDict()
        self._chains: OrderedDict[str, _Chain] = OrderedDict()
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._version = _langchain_version()

    # -- chain runs: only used to know the LangGraph graph and node --------------

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        try:
            name = kwargs.get("name")
            if not isinstance(name, str) and isinstance(serialized, Mapping):
                name = serialized.get("name")
            is_node = any(isinstance(t, str) and t.startswith(_NODE_TAG) for t in tags or ())
            parent = str(parent_run_id) if parent_run_id is not None else None
            with self._lock:
                if is_node and parent is not None:
                    # LangGraph tags each node's run `graph:step:<n>`: the
                    # run above a node is the graph that ran it.
                    above = self._chains.get(parent)
                    if above is not None:
                        above.is_graph = True
                self._chains[str(run_id)] = _Chain(
                    name if isinstance(name, str) else None, parent, is_node
                )
                if len(self._chains) > MAX_CHAINS:
                    self._chains.popitem(last=False)
        except Exception as exc:
            self._error(exc)

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            self._chains.pop(str(run_id), None)

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            self._chains.pop(str(run_id), None)

    # -- model runs ---------------------------------------------------------------

    def on_chat_model_start(
        self,
        serialized: dict[str, Any] | None,
        messages: list[list[Any]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._llm_start(
            serialized,
            request_body(messages=messages),
            "chat",
            run_id,
            parent_run_id,
            metadata,
            kwargs,
        )

    def on_llm_start(
        self,
        serialized: dict[str, Any] | None,
        prompts: list[str],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._llm_start(
            serialized,
            request_body(prompts=prompts),
            "llm",
            run_id,
            parent_run_id,
            metadata,
            kwargs,
        )

    def on_llm_new_token(self, token: Any, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            pending = self._pending.get(str(run_id))
            if pending is not None:
                pending.streamed = True

    def on_llm_end(self, response: Any, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            pending = self._take(run_id, "llm")
            if pending is None:
                return
            tokens_in, tokens_out = token_usage(response)
            data: dict[str, Any] = {
                **pending.base,
                "body_sha256": hash_value(response_body(response)),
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
        except Exception as exc:
            self._error(exc)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            pending = self._take(run_id, "llm")
            if pending is None:
                return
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
        except Exception as exc:
            self._error(exc)

    # -- tool runs ------------------------------------------------------------------

    def on_tool_start(
        self,
        serialized: dict[str, Any] | None,
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        refuse = False
        try:
            meta = metadata if isinstance(metadata, Mapping) else {}
            context = self._context(parent_run_id)
            run_name = kwargs.get("name")
            base: dict[str, Any] = {
                **run_extra(meta, context, parent_run_id, self._version),
                "server": tool_server(meta),
                "tool": tool_name(serialized, run_name),
                "call_id": str(run_id),
            }
            call_id = kwargs.get("tool_call_id") or meta.get("lc_tool_call_id")
            if isinstance(call_id, str) and call_id:
                base["tool_call_id"] = cut(call_id)
            args_sha = hash_value(tool_args(input_str, inputs))
            client = self._client_for(meta, context, run_name)
            event = DeclaredEvent("mcp.call", {**base, "args_sha256": args_sha})
            refuse = not self._start(client, event)
            if not refuse:
                self._remember(run_id, _Pending("tool", client, base, time.monotonic(), args_sha))
                with self._lock:
                    self._stats.tool_calls += 1
        except Exception as exc:
            self._error(exc)
            refuse = self._strict
        if refuse:
            self._refuse()

    def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            pending = self._take(run_id, "tool")
            if pending is None:
                return
            data: dict[str, Any] = {
                **pending.base,
                "args_sha256": pending.args_sha256,
                "result_sha256": hash_value(tool_result(output)),
                "duration_ms": _elapsed_ms(pending.started),
            }
            if getattr(output, "status", None) == "error":
                # The tool failed and LangChain turned the error into a
                # ToolMessage (`handle_tool_error`): the run "succeeded".
                data["tool_status"] = "error"
            self._emit(pending.client, DeclaredEvent("mcp.result", data))
        except Exception as exc:
            self._error(exc)

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            pending = self._take(run_id, "tool")
            if pending is None:
                return
            data: dict[str, Any] = {
                **pending.base,
                "args_sha256": pending.args_sha256,
                "result_sha256": hash_value(None),
                "duration_ms": _elapsed_ms(pending.started),
                "error": error_name(error),
            }
            self._emit(pending.client, DeclaredEvent("mcp.result", data))
        except Exception as exc:
            self._error(exc)

    # -- public helpers -----------------------------------------------------------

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
        """Flush and close the clients the handler created (not a client passed to it).

        The handler can still be used afterwards: it creates new clients.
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

    # -- internals ------------------------------------------------------------------

    def _all_clients(self) -> list[Client]:
        with self._lock:
            clients = list(self._clients.values())
        if self._fixed is not None:
            clients.append(self._fixed)
        return clients

    def _llm_start(
        self,
        serialized: object,
        body: object,
        call_type: str,
        run_id: UUID,
        parent_run_id: UUID | None,
        metadata: object,
        kwargs: Mapping[str, Any],
    ) -> None:
        refuse = False
        try:
            meta = metadata if isinstance(metadata, Mapping) else {}
            params = kwargs.get("invocation_params")
            params = params if isinstance(params, Mapping) else {}
            context = self._context(parent_run_id)
            run_name = kwargs.get("name")
            base: dict[str, Any] = {
                **run_extra(meta, context, parent_run_id, self._version),
                "provider": llm_provider(meta, serialized),
                "model": llm_model(meta, params, serialized),
                "request_id": str(run_id),
                "call_type": call_type,
            }
            client = self._client_for(meta, context, run_name)
            event = DeclaredEvent(
                "llm.request",
                {**base, "body_sha256": hash_value(body), "tokens_in": 0, "tokens_out": 0},
            )
            refuse = not self._start(client, event)
            if not refuse:
                self._remember(run_id, _Pending("llm", client, base, time.monotonic()))
                with self._lock:
                    self._stats.llm_calls += 1
        except Exception as exc:
            self._error(exc)
            refuse = self._strict
        if refuse:
            self._refuse()

    def _start(self, client: Client, event: DeclaredEvent) -> bool:
        """Declare the start event. False only when strict mode must refuse the call."""
        if not self._strict:
            self._emit(client, event)
            return True
        event.data["declared_before_call"] = True
        dropped = self._dropped_so_far()
        if dropped:
            event.data["connector_dropped"] = dropped
        accepted = client.send_now(event.kind, event.data)
        with self._lock:
            if accepted:
                self._stats.strict_declared += 1
        return accepted

    def _refuse(self) -> None:
        with self._lock:
            self._stats.strict_refused += 1
        raise UndeniaUnavailableError

    def _context(self, parent_run_id: UUID | None) -> RunContext:
        """The innermost LangGraph node above the run, and the graph that ran it."""
        node: str | None = None
        graph: str | None = None
        current = str(parent_run_id) if parent_run_id is not None else None
        with self._lock:
            for _ in range(MAX_PARENT_WALK):
                if current is None:
                    break
                chain = self._chains.get(current)
                if chain is None:
                    break
                if chain.is_node and node is None:
                    node = chain.name
                    above = self._chains.get(chain.parent) if chain.parent else None
                    if above is not None and above.is_graph:
                        graph = above.name
                    break
                current = chain.parent
        return RunContext(graph=graph, node=node)

    def _client_for(self, meta: Mapping[str, Any], context: RunContext, run_name: object) -> Client:
        if self._fixed is not None:
            return self._fixed
        agent_id, agent_name = resolve_agent(
            meta, context, run_name, self._agent_from, self._default_agent_id
        )
        return self._client(agent_id, agent_name)

    def _remember(self, run_id: UUID, pending: _Pending) -> None:
        with self._lock:
            self._pending[str(run_id)] = pending
            if len(self._pending) > MAX_PENDING:
                self._pending.popitem(last=False)
                self._stats.pending_evicted += 1

    def _take(self, run_id: UUID, kind: str) -> _Pending | None:
        with self._lock:
            pending = self._pending.get(str(run_id))
            if pending is None or pending.kind != kind:
                self._stats.unmatched_ends += 1
                return None
            del self._pending[str(run_id)]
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
        message = f"langchain-undenia: {type(exc).__name__}"
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break LangChain.
            with contextlib.suppress(Exception):
                self._on_error(message)


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


_TRUE = {"1", "true", "yes", "on"}


def handler_from_env(environ: Mapping[str, str] | None = None) -> UndeniaCallbackHandler:
    """Build a handler from environment variables.

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` are read by the SDK client;
    ``UNDENIA_LANGCHAIN_AGENT_FROM`` is a comma-separated list of agent
    sources; ``UNDENIA_LANGCHAIN_DEFAULT_AGENT`` is the agent id used when
    none matches; ``UNDENIA_LANGCHAIN_STRICT=true`` turns strict mode on.
    """
    env = os.environ if environ is None else environ
    sources = [
        s.strip() for s in env.get("UNDENIA_LANGCHAIN_AGENT_FROM", "").split(",") if s.strip()
    ]
    return UndeniaCallbackHandler(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        agent_from=sources or DEFAULT_AGENT_SOURCES,
        default_agent_id=env.get("UNDENIA_LANGCHAIN_DEFAULT_AGENT") or DEFAULT_AGENT_ID,
        strict=env.get("UNDENIA_LANGCHAIN_STRICT", "").strip().lower() in _TRUE,
    )
