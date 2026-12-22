# SPDX-License-Identifier: Apache-2.0
"""The Hermes Agent plugin that declares model and tool calls to Undenia."""

from __future__ import annotations

import concurrent.futures
import contextlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from undenia.client import Client, ClientStats

from ._mapping import (
    DEFAULT_AGENT_ID,
    DeclaredEvent,
    api_error_event,
    api_request_event,
    api_response_event,
    auxiliary_request_event,
    auxiliary_response_event,
    resolve_agent,
    tool_call_event,
    tool_result_event,
)

__all__ = ["HOOKS", "ConnectorStats", "UndeniaPlugin", "plugin_from_env"]

ClientFactory = Callable[[str, str], Client]
ProfileGetter = Callable[[], "str | None"]
ToolsetLookup = Callable[[str], "str | None"]

STRICT_REFUSAL = (
    "Undenia could not record this tool call (strict mode), so it was not run. "
    "Check that the Undenia sensor or gateway is reachable."
)

#: Hermes hook name -> method of :class:`UndeniaPlugin`, in registration order.
HOOKS: dict[str, str] = {
    "pre_api_request": "on_pre_api_request",
    "post_api_request": "on_post_api_request",
    "api_request_error": "on_api_request_error",
    "pre_auxiliary_call": "on_pre_auxiliary_call",
    "post_auxiliary_call": "on_post_auxiliary_call",
    "pre_tool_call": "on_pre_tool_call",
    "post_tool_call": "on_post_tool_call",
}
AUXILIARY_HOOKS = frozenset({"pre_auxiliary_call", "post_auxiliary_call"})

_TRUE = frozenset({"1", "true", "yes", "on"})


def _hermes_version() -> str | None:
    try:
        return version("hermes-agent")
    except Exception:
        return None


def _registry_toolset(tool_name: str) -> str | None:
    """The toolset Hermes registered a tool in (``mcp-<server>`` for MCP tools)."""
    try:
        from tools.registry import registry  # noqa: PLC0415 - Hermes' own module, lazy

        toolset = registry.get_toolset_for_tool(tool_name)
    except Exception:
        return None
    return toolset if isinstance(toolset, str) and toolset else None


def _active_profile() -> str | None:
    try:
        from hermes_cli.profiles import get_active_profile_name  # noqa: PLC0415 - lazy

        name = get_active_profile_name()
    except Exception:
        return None
    return name if isinstance(name, str) else None


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaPlugin`, plus the sum of its clients' counters."""

    model_calls: int = 0
    model_errors: int = 0
    tool_calls: int = 0
    tool_results: int = 0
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


class UndeniaPlugin:
    """Declares each Hermes model call and tool call to Undenia.

    Hermes loads it through :func:`hermes_undenia.register`; the hooks below are
    plain callables that take the keyword arguments Hermes passes:

    ============================  ===================================
    Hermes hook                   Undenia event
    ============================  ===================================
    ``pre_api_request``           ``llm.request``
    ``post_api_request``          ``llm.response``
    ``api_request_error``         ``llm.response`` with ``error``
    ``pre/post_auxiliary_call``   ``llm.request`` / ``llm.response``
    ``pre_tool_call``             ``mcp.call``
    ``post_tool_call``            ``mcp.result``
    ============================  ===================================

    Only hashes of prompts, responses, tool arguments and results leave the
    process. A failure inside the connector never reaches Hermes: it is counted
    in :attr:`stats` and passed to ``on_error``.

    With ``strict=True``, each tool call is declared before it runs and blocked
    (``pre_tool_call`` returns a ``block`` directive) when Undenia does not
    accept the declaration within ``strict_timeout`` seconds. Model calls cannot
    be refused from a Hermes hook: put ``undenia-gateway`` in front of the
    provider for that.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        agent_id: str | None = None,
        default_agent_id: str = DEFAULT_AGENT_ID,
        profile: ProfileGetter | None = None,
        record_auxiliary: bool = True,
        max_clients: int = 64,
        client_factory: ClientFactory | None = None,
        toolset_lookup: ToolsetLookup | None = None,
        on_error: Callable[[str], None] | None = None,
        strict: bool = False,
        strict_timeout: float = 2.0,
        **client_options: Any,
    ) -> None:
        if not default_agent_id:
            raise ValueError("default_agent_id must not be empty")
        if not 1 <= max_clients <= 10_000:
            raise ValueError("max_clients out of range")
        if not 0 < strict_timeout <= 25:
            # Hermes blocks a tool whose pre_tool_call hook runs longer than
            # plugins.hook_callback_timeout (30 s by default).
            raise ValueError("strict_timeout out of range")
        self._endpoint = endpoint
        self._token = token
        self._agent_id = agent_id
        self._default_agent_id = default_agent_id
        self._profile = profile or _active_profile
        self._record_auxiliary = record_auxiliary
        self._max_clients = max_clients
        self._factory = client_factory or self._default_factory
        self._toolset = toolset_lookup or _registry_toolset
        self._on_error = on_error
        self._strict = strict
        self._strict_timeout = strict_timeout
        self._client_options = client_options
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._hermes_version = _hermes_version()

    # -- registration ---------------------------------------------------------------

    def hooks(self) -> dict[str, Callable[..., Any]]:
        """Hermes hook name -> callback, as :meth:`register` registers them."""
        out: dict[str, Callable[..., Any]] = {}
        for hook, method in HOOKS.items():
            if hook in AUXILIARY_HOOKS and not self._record_auxiliary:
                continue
            out[hook] = getattr(self, method)
        return out

    def register(self, ctx: Any) -> list[str]:
        """Register the hooks this Hermes version knows on a plugin context.

        Returns the names registered. Older Hermes releases lack some hooks
        (``api_request_error`` before 0.16, the auxiliary hooks before 0.20):
        those are skipped.
        """
        known: frozenset[str] | None
        try:
            from hermes_cli.plugins import VALID_HOOKS  # noqa: PLC0415 - Hermes' module, lazy

            known = frozenset(VALID_HOOKS)
        except Exception:
            known = None
        registered: list[str] = []
        for hook, callback in self.hooks().items():
            if known is not None and hook not in known:
                continue
            try:
                ctx.register_hook(hook, callback)
            except Exception as exc:
                self._error(f"hermes-undenia: register {hook}: {type(exc).__name__}")
                continue
            registered.append(hook)
        return registered

    # -- Hermes hooks -----------------------------------------------------------------

    def on_pre_api_request(self, **kwargs: Any) -> None:
        self._declare(lambda: api_request_event(kwargs, hermes_version=self._hermes_version))

    def on_post_api_request(self, **kwargs: Any) -> None:
        if self._declare(lambda: api_response_event(kwargs, hermes_version=self._hermes_version)):
            self._count("model_calls")

    def on_api_request_error(self, **kwargs: Any) -> None:
        if self._declare(lambda: api_error_event(kwargs, hermes_version=self._hermes_version)):
            self._count("model_errors")

    def on_pre_auxiliary_call(self, **kwargs: Any) -> None:
        self._declare(lambda: auxiliary_request_event(kwargs, hermes_version=self._hermes_version))

    def on_post_auxiliary_call(self, **kwargs: Any) -> None:
        if self._declare(
            lambda: auxiliary_response_event(kwargs, hermes_version=self._hermes_version)
        ):
            self._count("model_calls")

    def on_pre_tool_call(self, **kwargs: Any) -> dict[str, str] | None:
        """``mcp.call``; in strict mode, a ``block`` directive when it cannot be recorded."""
        if not self._strict:
            if self._declare(lambda: self._tool_call(kwargs)):
                self._count("tool_calls")
            return None
        try:
            accepted = self._declare_strict(kwargs)
        except Exception as exc:  # timeout or connector error: fail closed
            self._error(f"hermes-undenia: strict: {type(exc).__name__}")
            accepted = False
        if accepted:
            return None
        self._count("strict_refused")
        return {"action": "block", "message": STRICT_REFUSAL}

    def on_post_tool_call(self, **kwargs: Any) -> None:
        def build() -> DeclaredEvent:
            name = kwargs.get("tool_name")
            toolset = self._toolset(name) if isinstance(name, str) else None
            return tool_result_event(kwargs, toolset=toolset, hermes_version=self._hermes_version)

        if self._declare(build):
            self._count("tool_results")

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
        """Wait until every client has sent its queue. Returns False on timeout."""
        with self._lock:
            clients = list(self._clients.values())
        results = [c.flush(timeout) for c in clients]
        return all(results)

    def close(self, timeout: float = 5.0) -> bool:
        """Flush and close every client. The plugin can still be used afterwards."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
            executor, self._executor = self._executor, None
        results = [c.close(timeout) for c in clients]
        if executor is not None:
            executor.shutdown(wait=False)
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
        return all(results)

    # -- internals ------------------------------------------------------------------------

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

    def _client(self) -> Client:
        profile: str | None
        try:
            profile = self._profile()
        except Exception:
            profile = None
        agent_id, agent_name = resolve_agent(profile, self._agent_id, self._default_agent_id)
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

    def _count(self, name: str) -> None:
        with self._lock:
            setattr(self._stats, name, getattr(self._stats, name) + 1)

    def _error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break Hermes.
            with contextlib.suppress(Exception):
                self._on_error(message)

    def _dropped_so_far(self) -> int:
        s = self.stats
        return s.dropped_queue_full + s.dropped_after_retries + s.rejected

    def _tool_call(self, kwargs: Mapping[str, Any]) -> DeclaredEvent:
        name = kwargs.get("tool_name")
        toolset = self._toolset(name) if isinstance(name, str) else None
        return tool_call_event(kwargs, toolset=toolset, hermes_version=self._hermes_version)

    def _declare(self, build: Callable[[], DeclaredEvent]) -> bool:
        """Build one event and queue it. Never raises, never blocks."""
        try:
            event = build()
            dropped = self._dropped_so_far()
            if dropped:
                # Chained with the event: a reader sees that earlier events of
                # this process never reached Undenia.
                event.data["connector_dropped"] = dropped
            self._client().emit(event.kind, event.data)
        except Exception as exc:
            self._error(f"hermes-undenia: {type(exc).__name__}")
            return False
        return True

    def _send_strict(self, kwargs: Mapping[str, Any]) -> bool:
        event = self._tool_call(kwargs)
        event.data["declared_before_call"] = True
        return self._client().send_now(event.kind, event.data)

    def _declare_strict(self, kwargs: Mapping[str, Any]) -> bool:
        with self._lock:
            if self._executor is None:
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=4, thread_name_prefix="hermes-undenia-strict"
                )
            executor = self._executor
        future = executor.submit(self._send_strict, kwargs)
        accepted = future.result(timeout=self._strict_timeout)
        if accepted:
            self._count("strict_declared")
            self._count("tool_calls")
        return accepted


def _env_flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in _TRUE


def plugin_from_env(environ: Mapping[str, str] | None = None) -> UndeniaPlugin:
    """Build the plugin from environment variables (Hermes reads ``~/.hermes/.env``).

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` go to the SDK client;
    ``UNDENIA_HERMES_AGENT_ID`` names the agent for every profile;
    ``UNDENIA_HERMES_DEFAULT_AGENT`` names the agent of the default profile
    (``hermes``); ``UNDENIA_HERMES_AUXILIARY=false`` skips auxiliary model calls;
    ``UNDENIA_HERMES_STRICT=true`` turns strict mode on for tool calls, with
    ``UNDENIA_HERMES_STRICT_TIMEOUT`` seconds (default 2).
    """
    env = os.environ if environ is None else environ
    return UndeniaPlugin(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        agent_id=env.get("UNDENIA_HERMES_AGENT_ID") or None,
        default_agent_id=env.get("UNDENIA_HERMES_DEFAULT_AGENT") or DEFAULT_AGENT_ID,
        record_auxiliary=_env_flag(env, "UNDENIA_HERMES_AUXILIARY", True),
        strict=_env_flag(env, "UNDENIA_HERMES_STRICT", False),
        strict_timeout=float(env.get("UNDENIA_HERMES_STRICT_TIMEOUT") or 2.0),
    )
