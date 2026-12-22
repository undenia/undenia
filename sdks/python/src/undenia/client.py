# SPDX-License-Identifier: Apache-2.0
"""Send declared application events to the local sensor or to the gateway.

Agents use this client to *declare* what they do (LLM calls, MCP tool calls,
human approvals). Declared events are chained and signed by the sensor or the
gateway, never by the agent, and are cross-checked against what the sensor
observes.

Guarantees:

* **No sensitive content leaves the process in clear.** Prompts, bodies,
  arguments and results are replaced by their SHA-256 (SPEC.md §6), see
  :func:`sanitize_data`.
* **Never blocks or crashes the agent.** :meth:`Client.emit` only enqueues;
  a background thread sends batches with timeouts and bounded retries. When
  the bounded queue is full the newest event is dropped and counted.

Wire format (provisional until the sensor ingest API is frozen): each declared
event is the JCS form of ``{"v":1,"type":"declared","id","time","kind",
"agent","data","sdk"}``. Local transports (Unix socket, Windows named pipe)
carry one event per line. HTTPS posts ``{"events":[...]}`` to
``<endpoint>/v1/declared``.
"""

from __future__ import annotations

import atexit
import contextlib
import http.client
import os
import random
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import weakref
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from ._version import __version__
from .chain import MAX_STRING_BYTES, format_time
from .encoding import sha256_b64url, uuid7
from .jcs import MAX_SAFE_INTEGER, JcsError, canonicalize, number_to_string

__all__ = [
    "DEFAULT_ENDPOINT",
    "MAX_EVENT_BYTES",
    "SENSITIVE_KEYS",
    "Client",
    "ClientStats",
    "HttpsTransport",
    "NamedPipeTransport",
    "Transport",
    "TransportError",
    "UnixSocketTransport",
    "content_sha256",
    "sanitize_data",
    "transport_from_endpoint",
]

SDK_NAME = "undenia-python"

if sys.platform == "win32":  # pragma: no cover - platform specific
    DEFAULT_ENDPOINT = r"pipe://undenia-sdk"
elif sys.platform == "darwin":  # pragma: no cover - platform specific
    DEFAULT_ENDPOINT = "unix:///var/run/undenia/sdk.sock"
else:
    DEFAULT_ENDPOINT = "unix:///run/undenia/sdk.sock"

MAX_EVENT_BYTES = 1024 * 1024
"""Declared events larger than this after sanitizing are rejected."""

SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "args",
        "arguments",
        "authorization",
        "body",
        "completion",
        "content",
        "contents",
        "cookie",
        "headers",
        "input",
        "messages",
        "output",
        "password",
        "prompt",
        "prompts",
        "response",
        "result",
        "secret",
        "system",
        "text",
        "token",
    }
)
"""``data`` members whose value is always replaced by ``<name>_sha256``."""


def _hashable_bytes(value: object) -> bytes:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return canonicalize(_to_json(value, depth=0, sensitive=False))


def content_sha256(value: object) -> str:
    """base64url SHA-256 of content.

    ``bytes`` are hashed as is, ``str`` as UTF-8, anything else as the JCS of
    its JSON form (floats as RFC 8785 number strings).
    """
    return sha256_b64url(_hashable_bytes(value))


def _to_json(value: object, *, depth: int, sensitive: bool) -> Any:
    if depth > 32:
        raise ValueError("data is nested too deeply")
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value if -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER else str(value)
    if isinstance(value, float):
        # SPEC.md §3: floating-point values are carried as strings, written
        # like RFC 8785 numbers so that every SDK produces the same string.
        return number_to_string(value)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("data keys must be strings")
            is_binary = isinstance(item, (bytes, bytearray, memoryview))
            if sensitive and (key.lower() in SENSITIVE_KEYS or is_binary):
                out[f"{key}_sha256"] = content_sha256(item)
            else:
                out[key] = _to_json(item, depth=depth + 1, sensitive=sensitive)
        return out
    if isinstance(value, (list, tuple)):
        return [_to_json(item, depth=depth + 1, sensitive=sensitive) for item in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return content_sha256(value)
    raise TypeError(f"cannot encode {type(value).__name__} in event data")


def _truncate(value: Any) -> tuple[Any, bool]:
    if isinstance(value, str):
        raw = value.encode("utf-8")
        if len(raw) <= MAX_STRING_BYTES:
            return value, False
        return raw[:MAX_STRING_BYTES].decode("utf-8", errors="ignore"), True
    if isinstance(value, dict):
        truncated = False
        out = {}
        for key, item in value.items():
            out[key], t = _truncate(item)
            truncated |= t
        return out, truncated
    if isinstance(value, list):
        truncated = False
        items = []
        for item in value:
            new, t = _truncate(item)
            items.append(new)
            truncated |= t
        return items, truncated
    return value, False


def sanitize_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Make ``data`` safe to send.

    * members named in :data:`SENSITIVE_KEYS` (any depth, case-insensitive)
      and ``bytes`` values become ``<name>_sha256`` (base64url SHA-256);
    * floats and out-of-range integers become strings;
    * strings longer than 64 KiB are truncated and ``truncated`` is set.
    """
    clean = _to_json(data, depth=0, sensitive=True)
    clean, truncated = _truncate(clean)
    if truncated:
        clean["truncated"] = True
    result: dict[str, Any] = clean
    return result


class TransportError(Exception):
    """A batch could not be delivered. ``retryable`` tells whether to try again."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class Transport(Protocol):
    """Delivers a batch of serialized declared events (JCS bytes, no newline)."""

    def send(self, batch: list[bytes]) -> None: ...


class UnixSocketTransport:
    """Newline-delimited JSON over a Unix domain socket (Linux, macOS)."""

    def __init__(self, path: str, *, timeout: float = 2.0) -> None:
        self.path = path
        self.timeout = timeout

    def send(self, batch: list[bytes]) -> None:
        payload = b"".join(item + b"\n" for item in batch)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(self.timeout)
                sock.connect(self.path)
                sock.sendall(payload)
        except OSError as exc:
            raise TransportError(f"unix socket: {exc.strerror or exc}", retryable=True) from exc


class NamedPipeTransport:
    """Newline-delimited JSON over a Windows named pipe (``\\\\.\\pipe\\<name>``)."""

    def __init__(self, name: str) -> None:
        self.path = name if name.startswith("\\\\") else f"\\\\.\\pipe\\{name}"

    def send(self, batch: list[bytes]) -> None:
        payload = b"".join(item + b"\n" for item in batch)
        try:
            with open(self.path, "wb", buffering=0) as pipe:
                pipe.write(payload)
        except OSError as exc:
            raise TransportError(f"named pipe: {exc.strerror or exc}", retryable=True) from exc


class HttpsTransport:
    """HTTPS (TLS 1.3 minimum) to the Undenia gateway, optional mTLS.

    The bearer token is read once and never logged or included in errors.
    Redirects are not followed.
    """

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        timeout: float = 5.0,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("the gateway endpoint must be an https:// URL")
        if parsed.username or parsed.password:
            raise ValueError("credentials must not be embedded in the endpoint URL")
        self.host = parsed.hostname
        self.port = parsed.port or 443
        self.path = parsed.path.rstrip("/") + "/v1/declared"
        self.timeout = timeout
        self._token = token
        if ssl_context is None:
            ssl_context = ssl.create_default_context(cafile=os.environ.get("UNDENIA_CA_FILE"))
            cert, key = os.environ.get("UNDENIA_CLIENT_CERT"), os.environ.get("UNDENIA_CLIENT_KEY")
            if cert:
                ssl_context.load_cert_chain(cert, key)
        ssl_context.minimum_version = ssl.TLSVersion.TLSv1_3
        self._context = ssl_context

    def send(self, batch: list[bytes]) -> None:
        body = b'{"events":[' + b",".join(batch) + b"]}"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": f"{SDK_NAME}/{_version()}",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        conn = http.client.HTTPSConnection(
            self.host, self.port, timeout=self.timeout, context=self._context
        )
        try:
            conn.request("POST", self.path, body=body, headers=headers)
            response = conn.getresponse()
            response.read(4096)
            status = response.status
        except (OSError, http.client.HTTPException) as exc:
            raise TransportError(f"https: {type(exc).__name__}", retryable=True) from exc
        finally:
            conn.close()
        if 200 <= status < 300:
            return
        retryable = status in (408, 425, 429) or status >= 500
        raise TransportError(f"https: gateway answered {status}", retryable=retryable)


def transport_from_endpoint(
    endpoint: str, *, token: str | None = None, timeout: float = 2.0
) -> Transport:
    """Build a transport from ``unix://PATH``, ``pipe://NAME`` or ``https://HOST[:PORT]``."""
    if endpoint.startswith("unix://"):
        return UnixSocketTransport(endpoint[len("unix://") :], timeout=timeout)
    if endpoint.startswith("pipe://"):
        return NamedPipeTransport(endpoint[len("pipe://") :])
    if endpoint.startswith("\\\\.\\pipe\\"):
        return NamedPipeTransport(endpoint)
    if endpoint.startswith("https://"):
        return HttpsTransport(endpoint, token=token, timeout=timeout)
    raise ValueError("endpoint must start with unix://, pipe:// or https://")


def _version() -> str:
    return __version__


@dataclass
class ClientStats:
    """Counters of a :class:`Client`."""

    queued: int = 0
    sent: int = 0
    dropped_queue_full: int = 0
    dropped_after_retries: int = 0
    rejected: int = 0
    last_error: str | None = None


_clients: weakref.WeakSet[Client] = weakref.WeakSet()


@atexit.register
def _close_all() -> None:  # pragma: no cover - interpreter shutdown
    for client in list(_clients):
        client.close(timeout=1.0)


class Client:
    """Thread-safe, non-blocking emitter of declared events.

    >>> client = Client(agent_id="billing-bot")          # doctest: +SKIP
    >>> client.llm_request(provider="anthropic", model="m", request_id="r1",
    ...                    body=request_json)             # doctest: +SKIP
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        agent_id: str,
        agent_name: str = "",
        token: str | None = None,
        transport: Transport | None = None,
        queue_size: int = 1000,
        batch_size: int = 100,
        flush_interval: float = 0.5,
        timeout: float = 2.0,
        max_retries: int = 5,
        backoff_base: float = 0.2,
        backoff_max: float = 5.0,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        if not agent_id:
            raise ValueError("agent_id must not be empty")
        if not 1 <= queue_size <= 1_000_000 or not 1 <= batch_size <= 10_000:
            raise ValueError("queue_size or batch_size out of range")
        if max_retries < 0 or timeout <= 0 or flush_interval <= 0:
            raise ValueError("invalid timing parameters")
        if transport is None:
            endpoint = endpoint or os.environ.get("UNDENIA_ENDPOINT") or DEFAULT_ENDPOINT
            if token is None:
                token = os.environ.get("UNDENIA_TOKEN")
            transport = transport_from_endpoint(endpoint, token=token, timeout=timeout)
        self.agent = {"id": agent_id, "name": agent_name}
        self._transport = transport
        self._queue: deque[bytes] = deque()
        self._queue_size = queue_size
        self._batch_size = batch_size
        self._flush_interval = flush_interval
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._on_error = on_error
        self._cond = threading.Condition()
        self._inflight = 0
        self._closed = False
        self._thread: threading.Thread | None = None
        self._stats = ClientStats()
        self._rng = random.SystemRandom()
        _clients.add(self)

    # -- public API ---------------------------------------------------------

    @property
    def stats(self) -> ClientStats:
        with self._cond:
            return ClientStats(**vars(self._stats))

    def _encode(self, kind: str, data: Mapping[str, Any]) -> bytes:
        if not kind or not isinstance(kind, str):
            raise ValueError("kind must be a non-empty string")
        envelope = {
            "v": 1,
            "type": "declared",
            "id": uuid7(),
            "time": format_time(),
            "kind": kind,
            "agent": self.agent,
            "data": sanitize_data(data),
            "sdk": {"name": SDK_NAME, "version": _version()},
        }
        try:
            return canonicalize(envelope)
        except JcsError as exc:
            raise ValueError(f"event data is not representable: {exc}") from exc

    def emit(self, kind: str, data: Mapping[str, Any]) -> bool:
        """Sanitize and enqueue one declared event. Returns False if it was dropped.

        Raises ``TypeError``/``ValueError`` only for programming errors
        (unsupported value types, empty kind).
        """
        encoded = self._encode(kind, data)
        with self._cond:
            if self._closed:
                self._stats.rejected += 1
                return False
            if len(encoded) > MAX_EVENT_BYTES:
                self._stats.rejected += 1
                return False
            if len(self._queue) >= self._queue_size:
                self._stats.dropped_queue_full += 1
                return False
            self._queue.append(encoded)
            self._stats.queued += 1
            self._ensure_thread()
            if len(self._queue) >= self._batch_size:
                self._cond.notify_all()
        return True

    def send_now(self, kind: str, data: Mapping[str, Any]) -> bool:
        """Sanitize and send one declared event at once, bypassing the queue.

        Blocks for at most the transport timeout and makes one attempt.
        Returns True only when the transport accepted the event (written to
        the sensor socket or pipe, or answered 2xx by the gateway). For callers
        that must not proceed without evidence ("strict" modes); everyone else
        should use :meth:`emit`, which never blocks.
        """
        encoded = self._encode(kind, data)
        with self._cond:
            if self._closed or len(encoded) > MAX_EVENT_BYTES:
                self._stats.rejected += 1
                return False
        try:
            self._transport.send([encoded])
        except TransportError as exc:
            with self._cond:
                self._stats.dropped_after_retries += 1
            self._record_error(str(exc))
            return False
        with self._cond:
            self._stats.sent += 1
        return True

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until the queue is empty. Returns False on timeout."""
        deadline = time.monotonic() + timeout
        with self._cond:
            self._cond.notify_all()
            while self._queue or self._inflight:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(min(remaining, 0.05))
                self._cond.notify_all()
        return True

    def close(self, timeout: float = 5.0) -> bool:
        """Flush, then stop the background thread. Idempotent."""
        flushed = self.flush(timeout)
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, min(timeout, 1.0)))
        return flushed

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- SPEC.md §6 helpers ---------------------------------------------------

    def llm_request(
        self,
        *,
        provider: str,
        model: str,
        request_id: str,
        body: object,
        tokens_in: int = 0,
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        """Declare an ``llm.request``. ``body`` is hashed, never sent."""
        return self.emit(
            "llm.request",
            {
                **(extra or {}),
                "provider": provider,
                "model": model,
                "request_id": request_id,
                "body_sha256": content_sha256(body),
                "tokens_in": tokens_in,
                "tokens_out": 0,
            },
        )

    def llm_response(
        self,
        *,
        provider: str,
        model: str,
        request_id: str,
        body: object,
        tokens_in: int = 0,
        tokens_out: int = 0,
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        """Declare an ``llm.response``. ``body`` is hashed, never sent."""
        return self.emit(
            "llm.response",
            {
                **(extra or {}),
                "provider": provider,
                "model": model,
                "request_id": request_id,
                "body_sha256": content_sha256(body),
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
            },
        )

    def mcp_call(
        self,
        *,
        server: str,
        tool: str,
        call_id: str,
        args: object,
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        """Declare an ``mcp.call``. ``args`` are hashed, never sent."""
        return self.emit(
            "mcp.call",
            {
                **(extra or {}),
                "server": server,
                "tool": tool,
                "call_id": call_id,
                "args_sha256": content_sha256(args),
            },
        )

    def mcp_result(
        self,
        *,
        server: str,
        tool: str,
        call_id: str,
        args: object,
        result: object,
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        """Declare an ``mcp.result``. ``args`` and ``result`` are hashed, never sent."""
        return self.emit(
            "mcp.result",
            {
                **(extra or {}),
                "server": server,
                "tool": tool,
                "call_id": call_id,
                "args_sha256": content_sha256(args),
                "result_sha256": content_sha256(result),
            },
        )

    def approval_requested(
        self,
        *,
        request_id: str,
        action: str,
        approver: str = "",
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        """Declare an ``approval.requested`` (decision is ``"pending"``)."""
        return self.emit(
            "approval.requested",
            {
                **(extra or {}),
                "request_id": request_id,
                "action": action,
                "approver": approver,
                "decision": "pending",
            },
        )

    def approval_decided(
        self,
        *,
        request_id: str,
        action: str,
        approver: str,
        decision: str,
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        """Declare an ``approval.decided``."""
        return self.emit(
            "approval.decided",
            {
                **(extra or {}),
                "request_id": request_id,
                "action": action,
                "approver": approver,
                "decision": decision,
            },
        )

    # -- background sender ----------------------------------------------------

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="undenia-client", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            with self._cond:
                if not self._queue:
                    if self._closed:
                        return
                    self._cond.wait(self._flush_interval)
                if not self._queue:
                    if self._closed:
                        return
                    continue
                batch = [
                    self._queue.popleft() for _ in range(min(self._batch_size, len(self._queue)))
                ]
                self._inflight = len(batch)
            delivered = self._deliver(batch)
            with self._cond:
                self._inflight = 0
                if delivered:
                    self._stats.sent += len(batch)
                else:
                    self._stats.dropped_after_retries += len(batch)
                self._cond.notify_all()

    def _deliver(self, batch: list[bytes]) -> bool:
        attempt = 0
        while True:
            try:
                self._transport.send(batch)
            except TransportError as exc:
                self._record_error(str(exc))
                if not exc.retryable or attempt >= self._max_retries:
                    return False
            except Exception as exc:  # a custom transport must never kill the thread
                self._record_error(f"transport failed: {type(exc).__name__}")
                if attempt >= self._max_retries:
                    return False
            else:
                return True
            attempt += 1
            delay = self._rng.uniform(0, min(self._backoff_max, self._backoff_base * 2**attempt))
            with self._cond:
                if self._closed:
                    delay = min(delay, 0.05)
            time.sleep(delay)

    def _record_error(self, message: str) -> None:
        with self._cond:
            self._stats.last_error = message
        if self._on_error is not None:
            with contextlib.suppress(Exception):
                self._on_error(message)
