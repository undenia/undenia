# SPDX-License-Identifier: Apache-2.0
"""The LiteLLM callback that declares every call to Undenia."""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from litellm.integrations.custom_logger import CustomLogger
from undenia.client import Client, ClientStats
from undenia.encoding import uuid7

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

    With ``strict=True`` (proxy only), each model call is declared before it
    is sent, and refused with HTTP 503 when Undenia does not accept the
    declaration within ``strict_timeout`` seconds.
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
        strict: bool = False,
        strict_timeout: float = 2.0,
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
        if not 0 < strict_timeout <= 60:
            raise ValueError("strict_timeout out of range")
        self._strict = strict
        self._strict_timeout = strict_timeout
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
        self._predeclared: OrderedDict[str, None] = OrderedDict()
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

    async def async_pre_call_hook(
        self, user_api_key_dict: Any, cache: Any, data: Any, call_type: Any
    ) -> None:
        """Strict mode (proxy): declare the request first, refuse the call if that fails."""
        if not self._strict or not isinstance(data, dict):
            return
        try:
            accepted = await asyncio.wait_for(
                asyncio.to_thread(self._declare_before, user_api_key_dict, data, call_type),
                timeout=self._strict_timeout,
            )
        except Exception as exc:  # timeout or connector error: fail closed
            self._error(f"undenia-litellm: strict: {type(exc).__name__}")
            accepted = False
        if accepted:
            return
        with self._lock:
            self._stats.strict_refused += 1
        raise _refusal()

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

    def _declare_before(self, user: Any, data: dict[str, Any], call_type: Any) -> bool:
        the_id = data.get("litellm_call_id")
        if not isinstance(the_id, str) or not the_id:
            the_id = uuid7()
            data["litellm_call_id"] = the_id
        payload = _pre_call_payload(user, data, call_type, the_id)
        request = build_events(payload, data, litellm_version=self._litellm_version)[0]
        request.data["declared_before_call"] = True
        agent_id, agent_name = resolve_agent(
            payload, data, self._agent_from, self._default_agent_id
        )
        accepted = self._client(agent_id, agent_name).send_now(request.kind, request.data)
        if accepted:
            with self._lock:
                self._stats.strict_declared += 1
                self._predeclared[the_id] = None
                if len(self._predeclared) > _SEEN_IDS:
                    self._predeclared.popitem(last=False)
        return accepted

    def _was_predeclared(self, the_id: str) -> bool:
        with self._lock:
            if the_id in self._predeclared:
                del self._predeclared[the_id]
                return True
            return False

    def _dropped_so_far(self) -> int:
        s = self.stats
        return s.dropped_queue_full + s.dropped_after_retries + s.rejected

    def _record(self, kwargs: Any, response_obj: Any, *, failed: bool) -> None:
        try:
            kw: Mapping[str, Any] = kwargs if isinstance(kwargs, Mapping) else {}
            payload = kw.get("standard_logging_object")
            if not isinstance(payload, Mapping):
                with self._lock:
                    self._stats.calls_without_payload += 1
                return
            the_id = call_id(payload, kw)
            if not self._first_time(the_id):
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
            if the_id and self._was_predeclared(the_id):
                events = events[1:]  # the request was declared before the call
            dropped = self._dropped_so_far()
            client = self._client(agent_id, agent_name)
            for event in events:
                if dropped:
                    # Chained with the event: a reader sees that earlier events
                    # of this process never reached Undenia.
                    event.data["connector_dropped"] = dropped
                client.emit(event.kind, event.data)
            with self._lock:
                self._stats.calls_recorded += 1
        except Exception as exc:
            self._error(f"undenia-litellm: {type(exc).__name__}")


def _refusal() -> Exception:
    message = "Undenia could not record this call (strict mode): the call was not sent."
    try:
        from fastapi import HTTPException  # noqa: PLC0415 - only on the proxy

        return HTTPException(status_code=503, detail=message)
    except ImportError:  # pragma: no cover - SDK without the proxy extra
        return RuntimeError(message)


def _pre_call_payload(
    user: Any, data: Mapping[str, Any], call_type: Any, the_id: str
) -> dict[str, Any]:
    """A logging-payload-shaped view of a proxy request, before LiteLLM routes it."""

    def attr(name: str) -> Any:
        return getattr(user, name, None)

    metadata = data.get("metadata")
    model = data.get("model")
    return {
        "litellm_call_id": the_id,
        "call_type": str(call_type) if call_type else None,
        "model": model,
        "model_group": model,
        "custom_llm_provider": "litellm-proxy",
        "startTime": time.time(),
        "end_user": data.get("user") or attr("end_user_id"),
        "metadata": {
            "user_api_key_alias": attr("key_alias"),
            "user_api_key_team_alias": attr("team_alias"),
            "user_api_key_team_id": attr("team_id"),
            "user_api_key_user_id": attr("user_id"),
            "user_api_key_hash": attr("token"),
            "requester_metadata": metadata if isinstance(metadata, Mapping) else {},
        },
    }


def logger_from_env(environ: Mapping[str, str] | None = None) -> UndeniaLogger:
    """Build the logger from environment variables (used by the proxy instance).

    ``UNDENIA_ENDPOINT`` and ``UNDENIA_TOKEN`` are read by the SDK client;
    ``UNDENIA_LITELLM_AGENT_FROM`` is a comma-separated list of agent sources;
    ``UNDENIA_LITELLM_DEFAULT_AGENT`` is the agent id used when none matches;
    ``UNDENIA_LITELLM_STRICT=true`` turns strict mode on, with
    ``UNDENIA_LITELLM_STRICT_TIMEOUT`` seconds (default 2).
    """
    env = os.environ if environ is None else environ
    sources = [s.strip() for s in env.get("UNDENIA_LITELLM_AGENT_FROM", "").split(",") if s.strip()]
    return UndeniaLogger(
        env.get("UNDENIA_ENDPOINT") or None,
        token=env.get("UNDENIA_TOKEN") or None,
        agent_from=sources or DEFAULT_AGENT_SOURCES,
        default_agent_id=env.get("UNDENIA_LITELLM_DEFAULT_AGENT") or DEFAULT_AGENT_ID,
        strict=env.get("UNDENIA_LITELLM_STRICT", "").strip().lower() in {"1", "true", "yes", "on"},
        strict_timeout=float(env.get("UNDENIA_LITELLM_STRICT_TIMEOUT") or 2.0),
    )
