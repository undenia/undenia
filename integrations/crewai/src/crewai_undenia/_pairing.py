# SPDX-License-Identifier: Apache-2.0
"""Pairs the start and the end of a call before both are declared.

CrewAI runs synchronous event handlers in a thread pool, so the handler of
an end event can run before the handler of its start. Declaring both events
of a pair together, once both are known, keeps them in order in the chain
and drops the duplicate end events CrewAI emits for some failures.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import Any

__all__ = ["Pair", "Pairer"]

Pair = tuple[Any, Any]
"""``(start, end)``; either may be ``None`` when the other never came."""


class Pairer:
    """Thread-safe matching of start and end items by key."""

    def __init__(
        self,
        *,
        max_pending: int = 4096,
        end_grace: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max = max_pending
        self._grace = end_grace
        self._clock = clock
        self._lock = threading.Lock()
        self._starts: OrderedDict[Hashable, Any] = OrderedDict()
        self._ends: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._done: OrderedDict[Hashable, None] = OrderedDict()
        self.duplicates = 0

    def add_start(self, key: Hashable, item: Any) -> list[Pair]:
        """Record a start. Returns the pairs that are ready (this one if its end came first)."""
        with self._lock:
            ready = self._expired()
            if key in self._done or key in self._starts:
                self.duplicates += 1
                return ready
            pending_end = self._ends.pop(key, None)
            if pending_end is not None:
                self._finish(key)
                ready.append((item, pending_end[1]))
                return ready
            self._starts[key] = item
            while len(self._starts) > self._max:
                old_key, old = self._starts.popitem(last=False)
                self._finish(old_key)
                ready.append((old, None))
            return ready

    def add_end(self, key: Hashable, item: Any) -> list[Pair]:
        """Record an end. Returns the pairs that are ready (this one if its start is known)."""
        with self._lock:
            ready = self._expired()
            if key in self._done or key in self._ends:
                self.duplicates += 1
                return ready
            start = self._starts.pop(key, None)
            if start is not None:
                self._finish(key)
                ready.append((start, item))
                return ready
            self._ends[key] = (self._clock(), item)
            while len(self._ends) > self._max:
                old_key, (_, old) = self._ends.popitem(last=False)
                self._finish(old_key)
                ready.append((None, old))
            return ready

    def drain(self) -> list[Pair]:
        """Every pending item, as an incomplete pair (used when the listener closes)."""
        with self._lock:
            ready: list[Pair] = [(s, None) for s in self._starts.values()]
            ready += [(None, e) for _, e in self._ends.values()]
            for key in [*self._starts, *self._ends]:
                self._finish(key)
            self._starts.clear()
            self._ends.clear()
            return ready

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._starts) + len(self._ends)

    def _finish(self, key: Hashable) -> None:
        self._done[key] = None
        while len(self._done) > self._max:
            self._done.popitem(last=False)

    def _expired(self) -> list[Pair]:
        """Ends that waited longer than the grace period for a start that never came."""
        now = self._clock()
        ready: list[Pair] = []
        while self._ends:
            key, (when, item) = next(iter(self._ends.items()))
            if now - when < self._grace:
                break
            del self._ends[key]
            self._finish(key)
            ready.append((None, item))
        return ready
