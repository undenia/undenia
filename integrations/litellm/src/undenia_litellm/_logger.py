# SPDX-License-Identifier: Apache-2.0
"""The LiteLLM callback that declares every call to Undenia."""

from __future__ import annotations

import contextlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from litellm.integrations.custom_logger import CustomLogger
from undenia.client import Client, ClientStats

from ._mapping import (
    AGENT_SOURCES,
    DEFAULT_AGENT_ID,
    DEFAULT_AGENT_SOURCES,
    build_events,
    call_id,
    resolve_agent,
)

__all__ = ["ConnectorStats", "UndeniaLogger", "logger_from_env"]

ClientFactory = Callable[[str, str], Client]

_SEEN_IDS = 4096


def _litellm_version() -> str | None:
    try:
        return version("litellm")
    except Exception:
        return None


@dataclass
class ConnectorStats:
    """Counters of an :class:`UndeniaLogger`, plus the sum of its clients' counters."""

    calls_recorded: int = 0
    duplicates_skipped: int = 0
    calls_without_payload: int = 0
    errors: int = 0
    clients: int = 0
    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


class UndeniaLogger(CustomLogger):  # type: ignore[misc]
    """LiteLLM callback that declares each model and MCP tool call to Undenia.

    SDK::

        import litellm
        from undenia_litellm import UndeniaLogger

        litellm.callbacks = [UndeniaLogger()]

    Proxy (``config.yaml``)::

        litellm_settings:
          callbacks: undenia_litellm.proxy_handler_instance

    Only hashes of prompts, responses, tool arguments and results leave the
    process. A failure inside the connector never reaches LiteLLM: it is
    counted in :attr:`stats` and passed to ``on_error``.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        token: str | None = None,
        agent_from: Sequence[str] = DEFAULT_AGENT_SOURCES,
        default_agent_id: str = DEFAULT_AGENT_ID,
        max_clients: int = 256,
        client_factory: ClientFactory | None = None,
        on_error: Callable[[str], None] | None = None,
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
        self._endpoint = endpoint
        self._token = token
        self._agent_from = tuple(agent_from)
        self._default_agent_id = default_agent_id
        self._max_clients = max_clients
        self._client_options = client_options
        self._factory = client_factory or self._default_factory
        self._on_error = on_error
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, Client] = OrderedDict()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._stats = ConnectorStats()
        self._retired = ClientStats()
        self._litellm_version = _litellm_version()

    # -- LiteLLM hooks ----------------------------------------------------------

    def log_success_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        self._record(kwargs, response_obj, failed=False)

    async def async_log_success_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        self._record(kwargs, response_obj, failed=False)

    def log_failure_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        self._record(kwargs, response_obj, failed=True)

    async def async_log_failure_event(
        self, kwargs: Any, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        self._record(kwargs, response_obj, failed=True)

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
        """Flush and close every client. The logger can still be used afterwards."""
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        results = [c.close(timeout) for c in clients]
        ok = all(results)
        with self._lock:
            for c in clients:
                self._absorb(c.stats)
        return ok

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

    def _first_time(self, call_id: str) -> bool:
        if not call_id:
            return True
        with self._lock:
            if call_id in self._seen:
                self._stats.duplicates_skipped += 1
                return False
            self._seen[call_id] = None
            if len(self._seen) > _SEEN_IDS:
                self._seen.popitem(last=False)
        return True

    def _error(self, message: str) -> None:
        with self._lock:
            self._stats.errors += 1
            self._stats.last_error = message
        if self._on_error is not None:
            # A broken callback must not break LiteLLM.
            with contextlib.suppress(Exception):
                self._on_error(message)

    def _record(self, kwargs: Any, response_obj: Any, *, failed: bool) -> None:
        try:
            kw: Mapping[str, Any] = kwargs if isinstance(kwargs, Mapping) else {}
            payload = kw.get("standard_logging_object")
            if not isinstance(payload, Mapping):
                with self._lock:
                    self._stats.calls_without_payload += 1
                return
            if not self._first_time(call_id(payload, kw)):
                return
            events = build_events(
                payload,
                kw,
                response_obj,
                failed=failed,
                exception=kw.get("exception"),
                litellm_version=self._litellm_version,
            )
            agent_id, agent_name = resolve_agent(
                payload, kw, self._agent_from, self._default_agent_id
            )
            client = self._client(agent_id, agent_name)
            for event in events:
                client.emit(event.kind, event.data)
            with self._lock:
                self._stats.calls_recorded += 1
        except Exception as exc:
            self._error(f"undenia-litellm: {type(exc).__name__}")


def logger_from_env(environ: Mapping[str, str] | None = None) -> UndeniaLogger:
    """Build the logger from environment variables (used by the proxy instance).

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` are read by the SDK client;
    ``UNDENIA_LITELLM_AGENT_FROM`` is a comma-separated list of agent sources;
    ``UNDENIA_LITELLM_DEFAULT_AGENT`` is the agent id used when none matches.
    """
    env = os.environ if environ is None else environ
    sources = [s.strip() for s in env.get("UNDENIA_LITELLM_AGENT_FROM", "").split(",") if s.strip()]
    return UndeniaLogger(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        agent_from=sources or DEFAULT_AGENT_SOURCES,
        default_agent_id=env.get("UNDENIA_LITELLM_DEFAULT_AGENT") or DEFAULT_AGENT_ID,
    )
