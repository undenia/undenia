# SPDX-License-Identifier: Apache-2.0
"""The ContextForge plugin that declares every tool invocation to Undenia."""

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
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from cpex.framework import (
    Plugin,
    PluginConfig,
    PluginContext,
    PluginViolation,
    ToolPostInvokePayload,
    ToolPostInvokeResult,
    ToolPreInvokePayload,
    ToolPreInvokeResult,
)
from undenia.client import Client

from ._mapping import (
    DeclaredEvent,
    context_of,
    tool_call_event,
    tool_identity,
    tool_result_event,
)

__all__ = ["STRICT_REFUSAL_CODE", "ConnectorStats", "UndeniaPlugin"]

STRICT_REFUSAL_CODE = "UNDENIA_NOT_RECORDED"
STRICT_REASON = "Undenia could not record this tool call"
STRICT_DESCRIPTION = (
    "Undenia could not record this tool call (strict mode), so it was not run. "
    "Check that the Undenia sensor or gateway is reachable."
)
DEFAULT_AGENT_ID = "contextforge"
STATE_KEY = "undenia"
# The plugin modes in which ContextForge obeys a refusal.
BLOCKING_MODES = frozenset({"sequential", "concurrent"})
SETTINGS = frozenset(
    {
        "endpoint",
        "token",
        "agent_id",
        "agent_name",
        "strict",
        "strict_timeout",
        "queue_size",
        "timeout",
    }
)
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"", "0", "false", "no", "off"})
_MAX_CLOSED = 10_000


def _host_version() -> str | None:
    try:
        return version("mcp-contextforge-gateway")
    except PackageNotFoundError:
        return None


def parse_bool(value: object, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
    raise ValueError(f"{name} must be true or false")


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaPlugin`, with those of its SDK client."""

    tool_calls: int = 0
    tool_results: int = 0
    tool_errors: int = 0
    unmatched: int = 0
    strict_declared: int = 0
    strict_refused: int = 0
    errors: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


class UndeniaPlugin(Plugin):
    """ContextForge plugin that declares tool invocations to Undenia.

    In ``plugins/config.yaml``::

        plugins:
          - name: Undenia
            kind: contextforge_undenia.UndeniaPlugin
            hooks: [tool_pre_invoke, tool_post_invoke]
            mode: sequential
            priority: 1000

    ``tool_pre_invoke`` becomes ``mcp.call`` and ``tool_post_invoke`` becomes
    ``mcp.result``. Only hashes of arguments and results leave the process. A
    failure inside the plugin never reaches the gateway: it is counted in
    :attr:`stats` and passed to ``on_error``.

    With ``strict: true``, each call is declared before it runs, and it does
    not run when Undenia does not accept the declaration within
    ``strict_timeout`` seconds: the plugin returns a violation whose code is
    ``UNDENIA_NOT_RECORDED``.

    Settings go in the plugin's ``config`` mapping; left out, they are read
    from ``UNDENIA_ENDPOINT``, ``UNDENIA_TOKEN``,
    ``UNDENIA_CONTEXTFORGE_AGENT_ID``, ``UNDENIA_CONTEXTFORGE_STRICT`` and
    ``UNDENIA_CONTEXTFORGE_STRICT_TIMEOUT``.
    """

    def __init__(
        self,
        config: PluginConfig,
        *,
        client: Client | None = None,
        on_error: Callable[[str], None] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(config)
        env = os.environ if environ is None else environ
        settings = dict(config.config or {})
        unknown = sorted(set(settings) - SETTINGS)
        if unknown:
            # A mistyped "strict" must not silently leave calls unprotected.
            raise ValueError(f"unknown Undenia plugin settings: {', '.join(unknown)}")

        def setting(name: str, variable: str, default: Any = None) -> Any:
            value = settings.get(name)
            if value is None or value == "":
                value = env.get(variable) or default
            return value

        self._strict = parse_bool(setting("strict", "UNDENIA_CONTEXTFORGE_STRICT", False), "strict")
        if self._strict and str(getattr(config.mode, "value", config.mode)) not in BLOCKING_MODES:
            raise ValueError("strict needs `mode: sequential`: other modes ignore a refusal")
        try:
            self._strict_timeout = float(
                setting("strict_timeout", "UNDENIA_CONTEXTFORGE_STRICT_TIMEOUT", 2)
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("strict_timeout must be a number") from exc
        if not 0 < self._strict_timeout <= 25:
            # ContextForge stops a hook after 30 seconds (PLUGINS_PLUGIN_TIMEOUT).
            raise ValueError("strict_timeout out of range")
        self._on_error = on_error
        self._client_options: dict[str, Any] = {
            "agent_id": str(setting("agent_id", "UNDENIA_CONTEXTFORGE_AGENT_ID", DEFAULT_AGENT_ID)),
            "agent_name": str(settings.get("agent_name") or "ContextForge gateway"),
            "token": setting("token", "UNDENIA_TOKEN"),
            "on_error": on_error,
        }
        for name in ("queue_size", "timeout"):
            if settings.get(name) is not None:
                self._client_options[name] = settings[name]
        self._endpoint = setting("endpoint", "UNDENIA_ENDPOINT")
        self._client = client or Client(self._endpoint, **self._client_options)
        self._lock = threading.Lock()
        self._closed: OrderedDict[str, None] = OrderedDict()
        self._stats = ConnectorStats()
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._host_version = _host_version()

    # -- ContextForge hooks -------------------------------------------------------

    async def tool_pre_invoke(
        self, payload: ToolPreInvokePayload, context: PluginContext
    ) -> ToolPreInvokeResult:
        """Declare ``mcp.call``; in strict mode, refuse the call when it is not accepted."""
        try:
            call_id = f"cf-{uuid.uuid4().hex}"
            cc = context_of(context)
            identity = tool_identity(payload.name, context)
            event = tool_call_event(
                cc, identity, payload.args, call_id=call_id, host_version=self._host_version
            )
            context.state[STATE_KEY] = {
                "call_id": call_id,
                "args_sha256": event.data["args_sha256"],
                "started": time.monotonic(),
            }
        except Exception as exc:
            self._error(f"contextforge-undenia: {type(exc).__name__}")
            return self._refusal() if self._strict else ToolPreInvokeResult()
        if not self._strict:
            self._declare(event)
            self._count("tool_calls")
            return ToolPreInvokeResult()
        if await self._declare_strict(event):
            self._count("tool_calls")
            return ToolPreInvokeResult()
        # ContextForge runs no post hook after a refusal, so both events are queued
        # here: if Undenia comes back, the chain shows the refused call.
        event.data["strict_refused"] = True
        self._declare(event)
        answer = tool_result_event(
            cc,
            identity,
            call_id=call_id,
            args_sha256=event.data["args_sha256"],
            result=None,
            status="blocked",
            host_version=self._host_version,
        )
        answer.data["error"] = "undenia_not_recorded"
        self._declare(answer)
        return self._refusal()

    async def tool_post_invoke(
        self, payload: ToolPostInvokePayload, context: PluginContext
    ) -> ToolPostInvokeResult:
        """Declare ``mcp.result``, once per call."""
        try:
            state = context.state.get(STATE_KEY)
            cc = context_of(context)
            identity = tool_identity(payload.name, context)
            missing = not isinstance(state, dict)
            if missing:
                state = {"call_id": f"cf-{uuid.uuid4().hex}"}
                self._count("unmatched")
            elif not self._close(state["call_id"]):
                # After a timeout ContextForge can run the hook twice for one call.
                return ToolPostInvokeResult()
            started = state.get("started")
            event = tool_result_event(
                cc,
                identity,
                call_id=state["call_id"],
                args_sha256=state.get("args_sha256"),
                result=payload.result,
                duration_ms=None if started is None else int((time.monotonic() - started) * 1000),
                host_version=self._host_version,
            )
            if missing:
                event.data["call_missing"] = True
            self._declare(event)
            self._count("tool_errors" if event.data["status"] == "error" else "tool_results")
        except Exception as exc:
            self._error(f"contextforge-undenia: {type(exc).__name__}")
        return ToolPostInvokeResult()

    async def shutdown(self) -> None:
        """Called by ContextForge when it stops: send what is queued."""
        try:
            await asyncio.to_thread(self._client.close, 5.0)
        except Exception as exc:
            self._error(f"contextforge-undenia: {type(exc).__name__}")
        with self._lock:
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False)

    # -- public helpers -------------------------------------------------------------

    @property
    def strict(self) -> bool:
        return self._strict

    @property
    def stats(self) -> ConnectorStats:
        client = self._client.stats
        with self._lock:
            out = ConnectorStats(**vars(self._stats))
        out.queued = client.queued
        out.sent = client.sent
        out.dropped_queue_full = client.dropped_queue_full
        out.dropped_after_retries = client.dropped_after_retries
        out.rejected = client.rejected
        out.last_error = client.last_error or out.last_error
        return out

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until the queue is sent. Returns False on timeout."""
        return self._client.flush(timeout)

    # -- internals --------------------------------------------------------------------

    def _close(self, call_id: str) -> bool:
        with self._lock:
            if call_id in self._closed:
                return False
            self._closed[call_id] = None
            while len(self._closed) > _MAX_CLOSED:
                self._closed.popitem(last=False)
        return True

    def _error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break the gateway.
            with contextlib.suppress(Exception):
                self._on_error(message)

    def _count(self, counter: str) -> None:
        with self._lock:
            setattr(self._stats, counter, getattr(self._stats, counter) + 1)

    def _declare(self, event: DeclaredEvent) -> None:
        """Queue an event; never raises, never waits for the network."""
        try:
            s = self._client.stats
            dropped = s.dropped_queue_full + s.dropped_after_retries + s.rejected
            if dropped:
                # Chained with the event: a reader sees that earlier events were lost.
                event.data["connector_dropped"] = dropped
            self._client.emit(event.kind, event.data)
        except Exception as exc:
            self._error(f"contextforge-undenia: {type(exc).__name__}")

    async def _declare_strict(self, event: DeclaredEvent) -> bool:
        """Send at once and wait at most ``strict_timeout``. False when not accepted."""
        try:
            event.data["declared_before_call"] = True
            with self._lock:
                if self._executor is None:
                    self._executor = concurrent.futures.ThreadPoolExecutor(
                        max_workers=16, thread_name_prefix="contextforge-undenia-strict"
                    )
                executor = self._executor
            future = asyncio.get_running_loop().run_in_executor(
                executor, self._client.send_now, event.kind, dict(event.data)
            )
            accepted = await asyncio.wait_for(future, timeout=self._strict_timeout)
        except Exception as exc:  # timeout or connector error: fail closed
            self._error(f"contextforge-undenia: strict: {type(exc).__name__}")
            accepted = False
        if accepted:
            self._count("strict_declared")
        return bool(accepted)

    def _refusal(self) -> ToolPreInvokeResult:
        self._count("strict_refused")
        return ToolPreInvokeResult(
            continue_processing=False,
            violation=PluginViolation(
                reason=STRICT_REASON, description=STRICT_DESCRIPTION, code=STRICT_REFUSAL_CODE
            ),
        )
