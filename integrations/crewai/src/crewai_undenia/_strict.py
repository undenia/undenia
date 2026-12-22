# SPDX-License-Identifier: Apache-2.0
"""Helpers of strict mode: declare a call before it runs, and remember it.

Nothing here imports CrewAI. In strict mode the listener's ``before_*``
hooks declare the request half of a call (``llm.request`` / ``mcp.call``)
with :meth:`undenia.client.Client.send_now` and refuse the call when that
fails. The event listener later sees the call end and must then declare only
the response half: :class:`Predeclared` links the two. See the "Strict mode"
section of ``design/0005-crewai-connector.md``.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

__all__ = [
    "REFUSAL_MESSAGE",
    "Predeclared",
    "send_before",
]

REFUSAL_MESSAGE = "Undenia could not record this call (strict mode): the call was not sent."

_SIZE = 4096


class _Sender(Protocol):
    def send_now(self, kind: str, data: Mapping[str, Any]) -> bool: ...


def send_before(client: _Sender, kind: str, data: Mapping[str, Any], timeout: float) -> bool:
    """Send one event at once; True only if Undenia accepted it within ``timeout`` seconds.

    The send runs in a daemon thread, so a transport that hangs past the
    deadline only costs that thread, never the caller. Any error counts as a
    refusal (strict mode fails closed).
    """
    outcome: list[bool] = []
    done = threading.Event()

    def run() -> None:
        try:
            outcome.append(bool(client.send_now(kind, data)))
        except Exception:
            outcome.append(False)
        finally:
            done.set()

    threading.Thread(target=run, name="crewai-undenia-strict", daemon=True).start()
    return done.wait(timeout) and bool(outcome and outcome[0])


class Predeclared:
    """Calls whose request half was declared before they ran, until their end is seen.

    A call is known by a *token*: the ``request_id`` / ``call_id`` of the
    declared request. CrewAI's own call id is known for some model calls
    (direct ``LLM.call``) and is then bound to the token; otherwise the
    listener finds the token in the context of CrewAI's events (the hook set
    it in the same context just before the call). Each token is taken once:
    a call can never consume another call's declaration. Bounded: the oldest
    entries are forgotten first.
    """

    def __init__(self, size: int = _SIZE) -> None:
        self._size = size
        self._lock = threading.Lock()
        self._tokens: OrderedDict[str, str | None] = OrderedDict()  # token -> CrewAI call id
        self._calls: OrderedDict[str, str] = OrderedDict()  # CrewAI call id -> token

    def __len__(self) -> int:
        with self._lock:
            return len(self._tokens)

    def add(self, token: str, call_id: str | None = None) -> None:
        with self._lock:
            self._tokens[token] = call_id
            if call_id:
                self._calls[call_id] = token
            self._trim()

    def bind(self, token: str, call_id: str) -> bool:
        """Attach CrewAI's call id to a token not yet attached to one. False otherwise."""
        with self._lock:
            if token not in self._tokens or self._tokens[token] is not None:
                return False
            self._tokens[token] = call_id
            self._calls[call_id] = token
            self._trim()
            return True

    def has_call(self, call_id: str) -> bool:
        with self._lock:
            return call_id in self._calls

    def take(self, call_id: str | None, tokens: Iterable[str | None]) -> str | None:
        """The token of a call that ended, removed; ``None`` if it was not declared before.

        CrewAI's call id wins; then the first of ``tokens`` (seen in the
        context of the call's events) that is still waiting and bound to no
        other call.
        """
        with self._lock:
            if call_id and call_id in self._calls:
                token = self._calls.pop(call_id)
                self._tokens.pop(token, None)
                return token
            for seen in tokens:
                if seen and seen in self._tokens and self._tokens[seen] is None:
                    del self._tokens[seen]
                    return seen
            return None

    def _trim(self) -> None:
        while len(self._tokens) > self._size:
            _, call_id = self._tokens.popitem(last=False)
            if call_id:
                self._calls.pop(call_id, None)
        while len(self._calls) > self._size:
            self._calls.popitem(last=False)
