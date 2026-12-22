# SPDX-License-Identifier: Apache-2.0
"""The Google ADK plugin that declares every model call and tool call to Undenia."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import os
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any

from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from undenia.client import Client, ClientStats

from ._mapping import (
    DEFAULT_AGENT_FORMAT,
    CallContext,
    DeclaredEvent,
    ToolIdentity,
    agent_identity,
    content_hash,
    context_of,
    get_member,
    model_error_event,
    request_event,
    response_event,
    tool_call_event,
    tool_identity,
    tool_result_event,
)

__all__ = [
    "STRICT_MODEL_REFUSAL",
    "STRICT_REFUSAL_CODE",
    "STRICT_TOOL_REFUSAL",
    "ConnectorStats",
    "UndeniaPlugin",
]

ClientFactory = Callable[[str, str], Client]

STRICT_REFUSAL_CODE = "UNDENIA_NOT_RECORDED"
STRICT_TOOL_REFUSAL = (
    "Undenia could not record this tool call (strict mode), so it was not run. "
    "Check that the Undenia sensor or gateway is reachable."
)
STRICT_MODEL_REFUSAL = (
    "Undenia could not record this model call (strict mode), so it was not sent. "
    "Check that the Undenia sensor or gateway is reachable."
)

DEFAULT_AGENT = "agent"
_TRUE = frozenset({"1", "true", "yes", "on", "all"})
_FALSE = frozenset({"", "0", "false", "no", "off"})
_STRICT_SCOPES = frozenset({"tools", "models"})

# Bounds on what the plugin keeps in memory between a callback and its pair.
_MAX_PENDING = 10_000


def _adk_version() -> str | None:
    try:
        return version("google-adk")
    except Exception:
        return None


def _now_ms() -> float:
    return time.monotonic() * 1000.0


def parse_strict(value: object) -> frozenset[str]:
    """Strict scopes from ``True``, ``False``, ``"tools"``, ``"models"``, ``"all"`` or a list."""
    if value is None or value is False:
        return frozenset()
    if value is True:
        return _STRICT_SCOPES
    if not isinstance(value, str):
        raise TypeError("strict must be a bool or one of: tools, models, all")
    scopes: set[str] = set()
    for raw in value.split(","):
        item = raw.strip().lower()
        if item in _FALSE:
            continue
        if item in _TRUE:
            scopes |= _STRICT_SCOPES
        elif item in _STRICT_SCOPES:
            scopes.add(item)
        else:
            raise ValueError(f"unknown strict scope: {item}")
    return frozenset(scopes)


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaPlugin`, plus the sum of its clients' counters."""

    model_calls: int = 0
    model_responses: int = 0
    model_errors: int = 0
    model_chunks: int = 0
    tool_calls: int = 0
    tool_results: int = 0
    tool_errors: int = 0
    unmatched: int = 0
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
class _PendingModel:
    request_id: str
    model: str | None
    started_ms: float
    chunks: int = 0
    blocked: bool = False


@dataclass
class _PendingTool:
    args_sha256: str
    started_ms: float
    blocked: bool = False


@dataclass
class _Bounded:
    """An insertion-ordered map that forgets its oldest entries past a bound."""

    limit: int = _MAX_PENDING
    items: OrderedDict[Any, Any] = field(default_factory=OrderedDict)

    def put(self, key: Any, value: Any) -> None:
        self.items[key] = value
        self.items.move_to_end(key)
        while len(self.items) > self.limit:
            self.items.popitem(last=False)

    def pop(self, key: Any) -> Any:
        return self.items.pop(key, None)

    def get(self, key: Any) -> Any:
        return self.items.get(key)


class UndeniaPlugin(BasePlugin):
    """ADK plugin that declares model calls and tool calls to Undenia.

    ::

        from google.adk.apps import App
        from google_adk_undenia import UndeniaPlugin

        app = App(name="support", root_agent=root_agent, plugins=[UndeniaPlugin()])

    ==============================  ======================================
    ADK plugin callback             Undenia event
    ==============================  ======================================
    ``before_model_callback``       ``llm.request``
    ``after_model_callback``        ``llm.response`` (final response only)
    ``on_model_error_callback``     ``llm.response`` with ``error``
    ``before_tool_callback``        ``mcp.call``
    ``after_tool_callback``         ``mcp.result``
    ``on_tool_error_callback``      ``mcp.result`` with ``error``
    ==============================  ======================================

    Only hashes of prompts, responses, tool arguments and results leave the
    process. A failure inside the plugin never reaches the agent: it is
    counted in :attr:`stats` and passed to ``on_error``.

    With ``strict`` (``True``, ``"tools"`` or ``"models"``), each tool call
    and/or model call is declared before it runs, and it does not run when
    Undenia does not accept the declaration within ``strict_timeout`` seconds:
    the tool gets ``{"error": ...}`` as its result, and the model call is
    answered with an ``LlmResponse`` whose ``error_code`` is
    ``UNDENIA_NOT_RECORDED``.

    Every argument has an environment variable, read when the argument is
    left out, so ``adk web --extra_plugins google_adk_undenia.UndeniaPlugin``
    works without code: ``UNDENIA_ENDPOINT``, ``UNDENIA_TOKEN``,
    ``UNDENIA_GOOGLE_ADK_AGENT_ID``, ``UNDENIA_GOOGLE_ADK_AGENT_FORMAT``,
    ``UNDENIA_GOOGLE_ADK_STRICT`` and ``UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT``.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        name: str = "undenia",
        agent_id: str | None = None,
        agent_id_format: str | None = None,
        default_agent: str = DEFAULT_AGENT,
        strict: bool | str | None = None,
        strict_timeout: float | None = None,
        max_clients: int = 256,
        client_factory: ClientFactory | None = None,
        on_error: Callable[[str], None] | None = None,
        environ: Mapping[str, str] | None = None,
        **client_options: Any,
    ) -> None:
        super().__init__(name=name)
        env = os.environ if environ is None else environ
        if strict is None:
            strict = env.get("UNDENIA_GOOGLE_ADK_STRICT") or False
        self._strict = parse_strict(strict)
        if strict_timeout is None:
            raw = env.get("UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT") or "2"
            try:
                strict_timeout = float(raw)
            except ValueError as exc:
                raise ValueError("UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT must be a number") from exc
        if not 0 < strict_timeout <= 60:
            raise ValueError("strict_timeout out of range")
        if not default_agent:
            raise ValueError("default_agent must not be empty")
        if not 1 <= max_clients <= 100_000:
            raise ValueError("max_clients out of range")
        self._endpoint = endpoint or env.get("UNDENIA_ENDPOINT") or None
        self._token = token or env.get("UNDENIA_TOKEN") or None
        self._agent_id = agent_id or env.get("UNDENIA_GOOGLE_ADK_AGENT_ID") or None
        self._agent_format = (
            agent_id_format or env.get("UNDENIA_GOOGLE_ADK_AGENT_FORMAT") or DEFAULT_AGENT_FORMAT
        )
        self._default_agent = default_agent
        self._strict_timeout = strict_timeout
        self._max_clients = max_clients
        self._client_options = client_options
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._models = _Bounded()
        self._tools = _Bounded()
        self._tool_done = _Bounded()
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._adk_version = _adk_version()

    # -- ADK plugin callbacks ---------------------------------------------------

    async def before_model_callback(self, *, callback_context: Any, llm_request: Any) -> Any:
        try:
            cc = context_of(callback_context)
            key = self._model_key(callback_context, cc)
            request_id = f"adk-{uuid.uuid4().hex}"
            event = request_event(
                cc, llm_request, request_id=request_id, adk_version=self._adk_version
            )
            pending = _PendingModel(
                request_id=request_id, model=event.data["model"], started_ms=_now_ms()
            )
            with self._lock:
                self._models.put(key, pending)
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")
            if "models" in self._strict:
                return self._refuse_model(None)
            return None
        if "models" not in self._strict:
            self._declare(cc, [event])
            self._count("model_calls")
            return None
        if await self._declare_strict(cc, event):
            self._count("model_calls")
            return None
        pending.blocked = True
        return self._refuse_model((cc, event, pending))

    async def after_model_callback(self, *, callback_context: Any, llm_response: Any) -> Any:
        try:
            cc = context_of(callback_context)
            key = self._model_key(callback_context, cc)
            if get_member(llm_response, "partial") is True:
                # Streamed chunk: the final, aggregated response follows.
                with self._lock:
                    pending = self._models.get(key)
                    if pending is not None:
                        pending.chunks += 1
                    self._stats.model_chunks += 1
                return None
            with self._lock:
                pending = self._models.pop(key)
            if pending is not None and pending.blocked:
                return None  # the refusal was recorded when it was made
            if pending is None:
                self._count("unmatched")
                model = get_member(llm_response, "model_version")
                event = response_event(
                    cc,
                    llm_response,
                    request_id=f"adk-{uuid.uuid4().hex}",
                    model=model if isinstance(model, str) else None,
                    adk_version=self._adk_version,
                )
                event.data["request_missing"] = True
            else:
                event = response_event(
                    cc,
                    llm_response,
                    request_id=pending.request_id,
                    model=pending.model,
                    chunks=pending.chunks,
                    duration_ms=int(_now_ms() - pending.started_ms),
                    adk_version=self._adk_version,
                )
            self._declare(cc, [event])
            self._count("model_responses")
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")
        return None

    async def on_model_error_callback(
        self, *, callback_context: Any, llm_request: Any, error: BaseException
    ) -> Any:
        try:
            cc = context_of(callback_context)
            key = self._model_key(callback_context, cc)
            with self._lock:
                pending = self._models.pop(key)
            if pending is not None and pending.blocked:
                return None
            if pending is None:
                self._count("unmatched")
                model = get_member(llm_request, "model")
                event = model_error_event(
                    cc,
                    error,
                    request_id=f"adk-{uuid.uuid4().hex}",
                    model=model if isinstance(model, str) else None,
                    adk_version=self._adk_version,
                )
                event.data["request_missing"] = True
            else:
                event = model_error_event(
                    cc,
                    error,
                    request_id=pending.request_id,
                    model=pending.model,
                    chunks=pending.chunks,
                    duration_ms=int(_now_ms() - pending.started_ms),
                    adk_version=self._adk_version,
                )
            self._declare(cc, [event])
            self._count("model_errors")
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")
        return None

    async def before_tool_callback(
        self, *, tool: Any, tool_args: dict[str, Any], tool_context: Any
    ) -> dict[str, Any] | None:
        try:
            cc = context_of(tool_context)
            identity = tool_identity(tool)
            args_sha = content_hash(tool_args)
            call_id = self._call_id(tool_context, cc, identity, args_sha)
            event = tool_call_event(
                cc, identity, tool_args, call_id=call_id, adk_version=self._adk_version
            )
            pending = _PendingTool(args_sha256=args_sha, started_ms=_now_ms())
            with self._lock:
                self._tools.put(call_id, pending)
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")
            if "tools" in self._strict:
                self._count("strict_refused")
                return {"error": STRICT_TOOL_REFUSAL}
            return None
        if "tools" not in self._strict:
            self._declare(cc, [event])
            self._count("tool_calls")
            return None
        if await self._declare_strict(cc, event):
            self._count("tool_calls")
            return None
        pending.blocked = True
        self._count("strict_refused")
        # Queued as well: if Undenia comes back, the chain shows the refused call.
        event.data["strict_refused"] = True
        self._declare(cc, [event])
        return {"error": STRICT_TOOL_REFUSAL}

    async def after_tool_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
        result: Any,
    ) -> dict[str, Any] | None:
        try:
            cc = context_of(tool_context)
            identity = tool_identity(tool)
            call_id, pending = self._pop_tool(tool_context, cc, identity, tool_args)
            if call_id is None:
                return None  # already recorded by on_tool_error_callback
            if pending is None:
                self._count("unmatched")
            status = "blocked" if pending is not None and pending.blocked else "ok"
            event = tool_result_event(
                cc,
                identity,
                call_id=call_id,
                args_sha256=pending.args_sha256 if pending else content_hash(tool_args),
                result=result,
                status=status,
                duration_ms=int(_now_ms() - pending.started_ms) if pending else None,
                adk_version=self._adk_version,
            )
            if status == "blocked":
                event.data["error"] = "undenia_not_recorded"
            if pending is None:
                event.data["call_missing"] = True
            self._declare(cc, [event])
            self._count("tool_results")
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
        error: BaseException,
    ) -> dict[str, Any] | None:
        try:
            cc = context_of(tool_context)
            identity = tool_identity(tool)
            call_id, pending = self._pop_tool(tool_context, cc, identity, tool_args)
            if call_id is None:
                return None
            with self._lock:
                # An error callback that recovers the call is followed by
                # after_tool_callback: the call is already recorded.
                self._tool_done.put(call_id, True)
            if pending is None:
                self._count("unmatched")
            event = tool_result_event(
                cc,
                identity,
                call_id=call_id,
                args_sha256=pending.args_sha256 if pending else content_hash(tool_args),
                result=None,
                status="cancelled" if isinstance(error, asyncio.CancelledError) else "error",
                error=error,
                duration_ms=int(_now_ms() - pending.started_ms) if pending else None,
                adk_version=self._adk_version,
            )
            if pending is None:
                event.data["call_missing"] = True
            self._declare(cc, [event])
            self._count("tool_errors")
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")
        return None

    async def close(self) -> None:
        """Called by ``Runner.close()`` in recent ADK releases: flush and close the clients."""
        try:
            await asyncio.to_thread(self.shutdown)
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")

    # -- public helpers -----------------------------------------------------------

    @property
    def strict(self) -> frozenset[str]:
        """The strict scopes in force: ``tools`` and/or ``models``."""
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
        """Wait until every client has sent its queue. Returns False on timeout."""
        with self._lock:
            clients = list(self._clients.values())
        results = [c.flush(timeout) for c in clients]  # flush every client, even after a timeout
        return all(results)

    def shutdown(self, timeout: float = 5.0) -> bool:
        """Flush and close every client. The plugin can still be used afterwards."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            executor, self._executor = self._executor, None
        results = [c.close(timeout) for c in clients]
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
        if executor is not None:
            executor.shutdown(wait=False)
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

    def _count(self, counter: str) -> None:
        with self._lock:
            setattr(self._stats, counter, getattr(self._stats, counter) + 1)

    def _identity(self, cc: CallContext) -> tuple[str, str]:
        agent_id, agent_name = agent_identity(cc, self._agent_format, self._default_agent)
        if self._agent_id:
            agent_id = self._agent_id
        return agent_id, agent_name

    def _dropped_so_far(self) -> int:
        s = self.stats
        return s.dropped_queue_full + s.dropped_after_retries + s.rejected

    def _declare(self, cc: CallContext, events: list[DeclaredEvent]) -> None:
        """Queue events; never raises, never waits for the network."""
        try:
            dropped = self._dropped_so_far()
            client = self._client(*self._identity(cc))
            for event in events:
                if dropped:
                    # Chained with the event: a reader sees that earlier events
                    # of this process never reached Undenia.
                    event.data["connector_dropped"] = dropped
                client.emit(event.kind, event.data)
        except Exception as exc:
            self._error(f"google-adk-undenia: {type(exc).__name__}")

    def _send_now(self, cc: CallContext, event: DeclaredEvent) -> bool:
        client = self._client(*self._identity(cc))
        return client.send_now(event.kind, event.data)

    async def _declare_strict(self, cc: CallContext, event: DeclaredEvent) -> bool:
        """Send at once and wait at most ``strict_timeout``. False when not accepted."""
        try:
            event.data["declared_before_call"] = True
            with self._lock:
                if self._executor is None:
                    self._executor = concurrent.futures.ThreadPoolExecutor(
                        max_workers=4, thread_name_prefix="google-adk-undenia-strict"
                    )
                executor = self._executor
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(executor, self._send_now, cc, event)
            accepted = await asyncio.wait_for(future, timeout=self._strict_timeout)
        except Exception as exc:  # timeout or connector error: fail closed
            self._error(f"google-adk-undenia: strict: {type(exc).__name__}")
            accepted = False
        if accepted:
            self._count("strict_declared")
        return bool(accepted)

    def _refuse_model(
        self, refused: tuple[CallContext, DeclaredEvent, _PendingModel] | None
    ) -> LlmResponse:
        self._count("strict_refused")
        response = LlmResponse(error_code=STRICT_REFUSAL_CODE, error_message=STRICT_MODEL_REFUSAL)
        if refused is not None:
            cc, event, pending = refused
            event.data["strict_refused"] = True
            answer = response_event(
                cc,
                response,
                request_id=pending.request_id,
                model=pending.model,
                adk_version=self._adk_version,
            )
            answer.data["status"] = "blocked"
            answer.data["error"] = "undenia_not_recorded"
            answer.data.pop("error_code", None)
            # Queued: if Undenia comes back, the chain shows the refused call.
            self._declare(cc, [event, answer])
        return response

    @staticmethod
    def _model_key(ctx: object, cc: CallContext) -> tuple[str, ...]:
        """Model calls carry no id: one agent makes one model call at a time per branch."""
        node_path = get_member(ctx, "node_path")
        return (
            cc.invocation_id or "",
            cc.branch or "",
            cc.agent_name or "",
            node_path if isinstance(node_path, str) else "",
        )

    @staticmethod
    def _call_id(ctx: object, cc: CallContext, identity: ToolIdentity, args_sha: str) -> str:
        call_id = get_member(ctx, "function_call_id")
        if isinstance(call_id, str) and call_id:
            return call_id
        # No function call id (a tool run outside a model turn): both callbacks
        # compute the same stand-in from what they share.
        return f"{cc.invocation_id or 'adk'}:{identity.tool}:{args_sha[:16]}"

    def _pop_tool(
        self, ctx: object, cc: CallContext, identity: ToolIdentity, tool_args: object
    ) -> tuple[str | None, _PendingTool | None]:
        args_sha = content_hash(tool_args)
        call_id = self._call_id(ctx, cc, identity, args_sha)
        with self._lock:
            if self._tool_done.pop(call_id) is not None:
                return None, None
            pending: _PendingTool | None = self._tools.pop(call_id)
        return call_id, pending
