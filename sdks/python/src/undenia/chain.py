# SPDX-License-Identifier: Apache-2.0
"""Events, entry hashes and hash chains (SPEC.md §3 and §4)."""

from __future__ import annotations

import datetime as _dt
import re
import threading
from collections.abc import Mapping
from typing import Any

from .encoding import EncodingError, b64url_decode, b64url_encode, is_uuid_v7, sha256, uuid7
from .jcs import MAX_SAFE_INTEGER, JcsError, canonicalize

__all__ = [
    "ENTRY_PREFIX",
    "EVENT_MEMBERS",
    "FORMAT_VERSION",
    "MAX_STRING_BYTES",
    "ZERO_HASH",
    "ChainWriter",
    "EventError",
    "entry_hash",
    "entry_hash_b64",
    "format_time",
    "validate_event",
    "validate_time",
]

FORMAT_VERSION = 1
ENTRY_PREFIX = b"undenia/v1/entry\x00"
ZERO_HASH = bytes(32)
EVENT_MEMBERS = frozenset({"v", "id", "sensor", "seq", "time", "kind", "agent", "data", "prev"})
MAX_STRING_BYTES = 64 * 1024
"""Producers SHOULD truncate ``data`` strings longer than this (SPEC.md §3)."""

_TIME_RE = re.compile(r"\A(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{9})Z\Z")


class EventError(ValueError):
    """Raised when an event does not follow SPEC.md §3."""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_time(value: object) -> bool:
    """True when ``value`` is RFC 3339 UTC with exactly 9 fractional digits and ``Z``."""
    if not isinstance(value, str):
        return False
    match = _TIME_RE.match(value)
    if match is None:
        return False
    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    try:
        _dt.date(year, month, day)
    except ValueError:
        return False
    # RFC 3339 allows a leap second (60).
    return hour <= 23 and minute <= 59 and second <= 60


def format_time(when: _dt.datetime | None = None, *, nanos: int | None = None) -> str:
    """Format a timestamp as required by SPEC.md §3 (``YYYY-MM-DDTHH:MM:SS.nnnnnnnnnZ``).

    ``nanos`` overrides the sub-second part (0 … 999 999 999).
    """
    if when is None:
        when = _dt.datetime.now(_dt.timezone.utc)
    if when.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    when = when.astimezone(_dt.timezone.utc)
    frac = when.microsecond * 1000 if nanos is None else nanos
    if not 0 <= frac <= 999_999_999:
        raise ValueError("nanos out of range")
    return when.strftime("%Y-%m-%dT%H:%M:%S") + f".{frac:09d}Z"


def validate_event(event: object) -> list[str]:
    """Return the list of SPEC.md §3 violations of ``event`` (empty when valid)."""
    if not isinstance(event, Mapping):
        return ["event is not an object"]
    problems: list[str] = []
    keys = set(event.keys())
    missing = sorted(EVENT_MEMBERS - keys)
    extra = sorted(str(k) for k in keys - EVENT_MEMBERS)
    if missing:
        problems.append("missing members: " + ", ".join(missing))
    if extra:
        problems.append("unexpected members: " + ", ".join(extra))
    v = event.get("v")
    if "v" in event and not (_is_int(v) and v == FORMAT_VERSION):
        problems.append("v must be the integer 1")
    for name in ("id", "sensor"):
        if name in event and not is_uuid_v7(event[name]):
            problems.append(f"{name} must be a lowercase UUID v7")
    seq = event.get("seq")
    if "seq" in event and not (
        isinstance(seq, int) and not isinstance(seq, bool) and 0 <= seq <= MAX_SAFE_INTEGER
    ):
        problems.append("seq must be an integer in 0 … 2^53-1")
    if "time" in event and not validate_time(event["time"]):
        problems.append("time must be RFC 3339 UTC with 9 fractional digits and Z")
    kind = event.get("kind")
    if "kind" in event and not (isinstance(kind, str) and kind):
        problems.append("kind must be a non-empty string")
    agent = event.get("agent")
    if "agent" in event:
        if not isinstance(agent, Mapping):
            problems.append("agent must be an object")
        else:
            if set(agent.keys()) != {"id", "name"}:
                problems.append("agent must have exactly the members id and name")
            if not isinstance(agent.get("id"), str) or not agent.get("id"):
                problems.append("agent.id must be a non-empty string")
            if "name" in agent and not isinstance(agent.get("name"), str):
                problems.append("agent.name must be a string")
    if "data" in event and not isinstance(event["data"], Mapping):
        problems.append("data must be an object")
    if "prev" in event:
        try:
            b64url_decode(event["prev"], length=32)
        except EncodingError:
            problems.append("prev must be base64url of 32 bytes")
    if not problems:
        try:
            canonicalize(event)
        except JcsError as exc:
            problems.append(f"not canonicalizable: {exc}")
    return problems


def entry_hash(event: Mapping[str, Any]) -> bytes:
    """``SHA-256("undenia/v1/entry" || 0x00 || JCS(event))`` (SPEC.md §4)."""
    return sha256(ENTRY_PREFIX + canonicalize(event))


def entry_hash_b64(event: Mapping[str, Any]) -> str:
    """base64url form of :func:`entry_hash`."""
    return b64url_encode(entry_hash(event))


def _bound_strings(value: Any) -> tuple[Any, bool]:
    """Truncate strings longer than MAX_STRING_BYTES (UTF-8) without splitting a character."""
    if isinstance(value, str):
        raw = value.encode("utf-8")
        if len(raw) <= MAX_STRING_BYTES:
            return value, False
        return raw[:MAX_STRING_BYTES].decode("utf-8", errors="ignore"), True
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        truncated = False
        for key, item in value.items():
            out[key], t = _bound_strings(item)
            truncated = truncated or t
        return out, truncated
    if isinstance(value, (list, tuple)):
        items = []
        truncated = False
        for item in value:
            new, t = _bound_strings(item)
            items.append(new)
            truncated = truncated or t
        return items, truncated
    return value, False


class ChainWriter:
    """Builds a valid hash chain for one sensor.

    The writer keeps only the sequence number and the previous entry hash, so
    it can resume an existing chain with ``start_seq`` and ``prev``.

    This is meant for tests, tools and self-hosted producers. Agent code that
    wants to *declare* actions should use :class:`undenia.client.Client`:
    declared events are chained by the sensor, not by the agent.
    """

    def __init__(
        self,
        sensor: str | None = None,
        *,
        start_seq: int = 0,
        prev: bytes | None = None,
    ) -> None:
        self.sensor = sensor if sensor is not None else uuid7()
        if not is_uuid_v7(self.sensor):
            raise EventError("sensor must be a lowercase UUID v7")
        if not (_is_int(start_seq) and 0 <= start_seq <= MAX_SAFE_INTEGER):
            raise EventError("start_seq out of range")
        if start_seq == 0 and prev not in (None, ZERO_HASH):
            raise EventError("a chain starting at seq 0 must have a zero prev")
        if start_seq > 0 and (prev is None or len(prev) != 32):
            raise EventError("resuming a chain needs the 32-byte previous entry hash")
        self._seq = start_seq
        self._prev = prev if prev is not None else ZERO_HASH
        self._lock = threading.Lock()

    @property
    def next_seq(self) -> int:
        """Sequence number of the next event."""
        return self._seq

    @property
    def head(self) -> bytes:
        """Entry hash of the last appended event (zero hash before the first one)."""
        return self._prev

    def append(
        self,
        kind: str,
        data: Mapping[str, Any],
        *,
        agent_id: str,
        agent_name: str = "",
        time: str | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        """Append one event and return it (as a fresh ``dict``)."""
        bounded, truncated = _bound_strings(dict(data))
        if truncated:
            bounded["truncated"] = True
        with self._lock:
            if self._seq > MAX_SAFE_INTEGER:
                raise EventError("sequence space exhausted")
            event: dict[str, Any] = {
                "v": FORMAT_VERSION,
                "id": event_id if event_id is not None else uuid7(),
                "sensor": self.sensor,
                "seq": self._seq,
                "time": time if time is not None else format_time(),
                "kind": kind,
                "agent": {"id": agent_id, "name": agent_name},
                "data": bounded,
                "prev": b64url_encode(self._prev),
            }
            problems = validate_event(event)
            if problems:
                raise EventError("; ".join(problems))
            self._prev = entry_hash(event)
            self._seq += 1
            return event
