# SPDX-License-Identifier: Apache-2.0
"""Independent verification of a JSON Lines export (SPEC.md §7).

This is an independent implementation of the reference verifier
(``undenia-verify``): same streaming rules, same finding codes, same JSON
report (``undenia-verify-report/1``) and same exit codes:

* ``0`` intact — every event is present, linked and signed by a key in force;
* ``1`` incomplete — nothing was forged, but evidence is unsigned or declared
  lost;
* ``2`` tampered — an event was modified, inserted, reordered or deleted
  (including a signed range removed between anchored segments), a signature
  is invalid, untrusted or by a retired key, or the sensor signed two
  histories;
* ``3`` input error — unreadable file, invalid keys file, empty export.

Lines are read one at a time and memory is bounded per sensor (at most
``MAX_UNSIGNED_WINDOW`` hashes of unsigned events and
``MAX_PENDING_CHECKPOINTS`` checkpoints waiting for their event).
"""

from __future__ import annotations

import enum
import json
import os
import unicodedata
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import IO, Any

from .chain import ZERO_HASH, entry_hash, validate_event
from .checkpoint import (
    is_small_order_encoding,
    validate_checkpoint,
    verify_checkpoint_signature,
    verify_key_rotation,
)
from .encoding import EncodingError, b64url_decode, is_uuid_v7
from .jcs import JcsError, parse

__all__ = [
    "COMPLETENESS_EXHAUSTIVE",
    "DEFAULT_MAX_FINDINGS",
    "INCOMPLETE_CODES",
    "INFO_CODES",
    "MAX_GAP_REASON_BYTES",
    "MAX_LINE_BYTES",
    "MAX_PENDING_CHECKPOINTS",
    "MAX_SENSORS",
    "MAX_UNSIGNED_WINDOW",
    "REPORT_FORMAT",
    "TAMPERED_CODES",
    "Finding",
    "KeyValidity",
    "Report",
    "SensorReport",
    "Status",
    "TrustedKeys",
    "Verifier",
    "VerifyInputError",
    "describe",
    "is_best_effort",
    "is_empty",
    "load_trusted_keys",
    "read_lines",
    "report_json",
    "sanitize_for_display",
    "verify_file",
    "verify_lines",
    "verify_stream",
]

REPORT_FORMAT = "undenia-verify-report/1"
DEFAULT_MAX_FINDINGS = 1000
MAX_SENSORS = 65_536
MAX_UNSIGNED_WINDOW = 1 << 20
MAX_PENDING_CHECKPOINTS = 1024
MAX_LINE_BYTES = 1 << 20
MAX_GAP_REASON_BYTES = 1024
_MAX_SAFE = 2**53 - 1

TAMPERED_CODES = frozenset(
    {
        "malformed_line",
        "line_too_long",
        "chain_broken",
        "out_of_order",
        "undeclared_gap",
        "bad_signature",
        "untrusted_key",
        "key_mismatch",
        "retired_key",
        "head_mismatch",
        "fork",
        "checkpoint_rollback",
        "invalid_key_rotation",
        "unexplained_deletion",
    }
)
INCOMPLETE_CODES = frozenset(
    {
        "unsigned_events",
        "declared_gap",
        "missing_signed_events",
        "malformed_gap_event",
        "limit_reached",
        "no_events",
    }
)
# Informative findings: never change the status (SPEC §6 ``completeness``).
INFO_CODES = frozenset({"best_effort_capture"})

COMPLETENESS_EXHAUSTIVE = "exhaustive"


def is_best_effort(data: Any) -> bool:
    """Whether an event's ``data`` says it comes from a best-effort capture:
    ``completeness`` is present and is anything but ``"exhaustive"`` (unknown
    and non-string values are read as best effort, the cautious reading)."""
    if not isinstance(data, dict) or "completeness" not in data:
        return False
    return bool(data["completeness"] != COMPLETENESS_EXHAUSTIVE)


@dataclass(frozen=True)
class KeyValidity:
    """A registered key and the positions it may sign, ``from_seq`` to
    ``until_seq`` inclusive (``None``: no end). See SPEC §5 and §7."""

    key: str
    from_seq: int = 0
    until_seq: int | None = None

    def contains(self, seq: int) -> bool:
        return seq >= self.from_seq and (self.until_seq is None or seq <= self.until_seq)


TrustedKeys = Mapping[str, Iterable["str | KeyValidity"]]
"""Registered keys: sensor UUID -> base64url Ed25519 public keys (valid at
every position, keys file version 1) or :class:`KeyValidity` entries (keys
file version 2)."""

_Out = tuple[str, int | None, int | None, str]


class Status(enum.IntEnum):
    """Verdict; the value is the CLI exit code."""

    INTACT = 0
    INCOMPLETE = 1
    TAMPERED = 2
    ERROR = 3


class VerifyInputError(Exception):
    """The input cannot be verified at all (exit code 3)."""


def sanitize_for_display(text: str, limit: int) -> str:
    """Escape control and bidirectional characters; cut after ``limit`` UTF-8 bytes."""
    out: list[str] = []
    size = 0
    for ch in text:
        if size >= limit:
            out.append("…")
            break
        code = ord(ch)
        if (
            unicodedata.category(ch) == "Cc"
            or code in (0x200E, 0x200F)
            or 0x202A <= code <= 0x202E
            or 0x2066 <= code <= 0x2069
        ):
            piece = f"\\u{{{code:x}}}"
        else:
            piece = ch
        out.append(piece)
        size += len(piece.encode("utf-8", "surrogatepass"))
    return "".join(out)


@dataclass(frozen=True)
class Finding:
    """One finding. ``code`` is stable; ``message`` is for humans (sanitized)."""

    severity: str
    code: str
    line: int | None
    sensor: str | None
    seq: int | None
    to_seq: int | None
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "line": self.line,
            "sensor": self.sensor,
            "seq": self.seq,
            "to_seq": self.to_seq,
            "message": self.message,
        }


@dataclass
class SensorReport:
    """Per-sensor summary required by SPEC.md §7 step 4."""

    sensor: str
    first_seq: int | None
    last_seq: int | None
    events: int
    checkpoints: int
    last_signed_seq: int | None
    keys: list[str]
    segments: list[dict[str, int]]
    gaps: list[dict[str, Any]]
    declared_gaps: list[dict[str, Any]]
    unsigned: list[dict[str, int]]
    best_effort_events: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sensor": self.sensor,
            "first_seq": self.first_seq,
            "last_seq": self.last_seq,
            "events": self.events,
            "checkpoints": self.checkpoints,
            "last_signed_seq": self.last_signed_seq,
            "keys": self.keys,
            "segments": self.segments,
            "gaps": self.gaps,
            "declared_gaps": self.declared_gaps,
            "unsigned": self.unsigned,
            "best_effort_events": self.best_effort_events,
        }


@dataclass
class Report:
    """Result of a verification (``undenia-verify-report/1``)."""

    status: Status
    key_source: str = "embedded"
    lines: int = 0
    events: int = 0
    checkpoints: int = 0
    tampered_findings: int = 0
    incomplete_findings: int = 0
    sensors: list[SensorReport] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    findings_omitted: int = 0
    error: str | None = None

    @property
    def exit_code(self) -> int:
        return int(self.status)

    @property
    def codes(self) -> list[str]:
        """Sorted set of the codes of the listed findings."""
        return sorted({f.code for f in self.findings})

    def first_tampered(self) -> Finding | None:
        return next((f for f in self.findings if f.severity == "tampered"), None)

    def to_dict(self) -> dict[str, Any]:
        if self.status is Status.ERROR:
            return {"format": REPORT_FORMAT, "status": "error", "error": self.error}
        return {
            "format": REPORT_FORMAT,
            "status": self.status.name.lower(),
            "key_source": self.key_source,
            "lines": self.lines,
            "events": self.events,
            "checkpoints": self.checkpoints,
            "tampered_findings": self.tampered_findings,
            "incomplete_findings": self.incomplete_findings,
            "sensors": [s.to_dict() for s in self.sensors],
            "findings": [f.to_dict() for f in self.findings],
            "findings_omitted": self.findings_omitted,
        }

    @classmethod
    def input_error(cls, message: str) -> Report:
        return cls(status=Status.ERROR, error=sanitize_for_display(message, 300))


def is_empty(report: Report) -> bool:
    """True when nothing could be read: the CLI then exits with 3 (input error)."""
    return report.events == 0 and report.checkpoints == 0 and report.tampered_findings == 0


@dataclass
class _Pending:
    seq: int
    head: bytes
    key: str
    line: int


@dataclass
class _Hole:
    start: int
    end: int
    line: int
    anchored: bool


@dataclass
class _Segment:
    start: int
    end: int
    signed_upto: int | None = None


@dataclass
class _KeyEntry:
    start: int
    key: str | None = None


@dataclass
class _Declared:
    start: int
    end: int
    reason: str
    seq: int
    line: int
    signed: bool = False


class _Sensor:
    def __init__(self, sensor_id: str) -> None:
        self.id = sensor_id
        self.last: tuple[int, bytes] | None = None
        self.first_seq: int | None = None
        self.events = 0
        self.segments: list[_Segment] = []
        self.window: deque[bytes] = deque()
        self.window_start = 0
        self.window_overflow = False
        self.max_cp: tuple[int, bytes] | None = None
        self.checkpoints = 0
        self.pending: list[_Pending] = []
        self.pending_overflow = False
        # Key in force from a position (None: not known yet).
        self.key_history: list[_KeyEntry] = []
        self.keys_seen: set[str] = set()
        # Key in force at the end of the previous segment: accepted for the
        # first checkpoint of a new segment even if not pinned.
        self.carried_key: str | None = None
        # Keys replaced by a valid rotation: never accepted again.
        self.retired: set[str] = set()
        self.holes: list[_Hole] = []
        self.declared: list[_Declared] = []
        # Events marked best effort, and (seq, line) of the first one.
        self.best_effort = 0
        self.first_best_effort: tuple[int, int] | None = None

    def key_entry(self, seq: int) -> _KeyEntry:
        if not self.key_history:
            self.key_history.append(_KeyEntry(0))
        for entry in reversed(self.key_history):
            if entry.start <= seq:
                return entry
        return self.key_history[0]

    def hash_at(self, seq: int) -> bytes | None:
        if self.last is None or seq < self.window_start or seq > self.last[0]:
            return None
        index = seq - self.window_start
        return self.window[index] if index < len(self.window) else None

    def mark_signed(self, seq: int) -> None:
        if self.segments:
            seg = self.segments[-1]
            if seq >= max(seg.start - 1, 0):
                seg.signed_upto = seq if seg.signed_upto is None else max(seg.signed_upto, seq)
        while self.window_start <= seq and self.window:
            self.window.popleft()
            self.window_start += 1
        if not self.window:
            self.window_start = max(self.window_start, seq + 1)
        positions = [i for i, entry in enumerate(self.key_history) if entry.start <= seq]
        if positions:
            del self.key_history[: positions[-1]]


def _seqs(start: int, end: int) -> str:
    if start == end:
        return f"the event at seq {start} is"
    return f"the events at seq {start} to {end} are"


def _covered(ranges: list[tuple[int, int]], start: int, end: int) -> bool:
    nxt = start
    for a, b in ranges:
        if a > nxt:
            break
        if b >= nxt:
            if b >= end:
                return True
            nxt = b + 1
    return False


def _key_order(key: str) -> bytes:
    return b64url_decode(key)


def _parse_gap(data: Mapping[str, Any], seq: int) -> tuple[int, int, str] | str:
    lo, hi, reason = data.get("from_seq"), data.get("to_seq"), data.get("reason")
    if type(lo) is not int or type(hi) is not int or lo < 0 or hi < 0:
        return "from_seq and to_seq must be integers in 0..=2^53-1"
    if not isinstance(reason, str):
        return "reason must be a string"
    if lo > hi:
        return "from_seq must be <= to_seq"
    if hi > seq:
        return "to_seq must be <= the gap event's seq"
    if len(reason.encode("utf-8")) > MAX_GAP_REASON_BYTES:
        return "reason must be at most 1024 bytes"
    return lo, hi, reason


class Verifier:
    """Streaming verifier: feed lines with :meth:`push_line`, then call :meth:`finish`."""

    def __init__(
        self,
        trusted_keys: TrustedKeys | None = None,
        *,
        max_findings: int = DEFAULT_MAX_FINDINGS,
    ) -> None:
        self.trusted: dict[str, dict[str, list[KeyValidity]]] | None = None
        self.legacy_keys = False
        if trusted_keys is not None:
            self.trusted = {}
            for sensor, keys in trusted_keys.items():
                registered = self.trusted.setdefault(sensor, {})
                for k in keys:
                    if isinstance(k, KeyValidity):
                        registered.setdefault(k.key, []).append(k)
                    else:
                        self.legacy_keys = True
                        registered.setdefault(k, []).append(KeyValidity(k))
        self.max_findings = max_findings
        self.sensors: dict[str, _Sensor] = {}
        self.findings: list[Finding] = []
        self.omitted = 0
        self.tampered = 0
        self.incomplete = 0
        self.lines = 0
        self.events = 0
        self.checkpoints = 0

    # -- findings -------------------------------------------------------------------

    def _report(
        self,
        code: str,
        line: int | None,
        sensor: str | None,
        seq: int | None,
        to_seq: int | None,
        message: str,
    ) -> None:
        if code in TAMPERED_CODES:
            severity = "tampered"
            self.tampered += 1
        elif code in INFO_CODES:
            severity = "info"
        else:
            severity = "incomplete"
            self.incomplete += 1
        if len(self.findings) >= self.max_findings:
            self.omitted += 1
            return
        self.findings.append(
            Finding(severity, code, line, sensor, seq, to_seq, sanitize_for_display(message, 300))
        )

    def _flush(self, line: int, sensor: str, out: list[_Out]) -> None:
        for code, seq, to_seq, message in out:
            self._report(code, line, sensor, seq, to_seq, message)

    def _is_registered(self, sensor: str, key: str) -> bool:
        return self.trusted is not None and key in self.trusted.get(sensor, {})

    def _allows(self, sensor: str, key: str, seq: int) -> bool:
        if self.trusted is None:
            return False
        return any(v.contains(seq) for v in self.trusted.get(sensor, {}).get(key, []))

    def _retired_message(self, seq: int, key: str) -> str:
        return (
            f"the checkpoint at seq {seq} is signed by key {key}, which the keys file does not "
            "allow at that position (retired or not yet valid)"
        )

    def _check_key(
        self, st: _Sensor, seq: int, key: str, valid_at: int | None = None
    ) -> tuple[str, str] | None:
        # A registered key signs only within its validity period, whatever the
        # export shows (it may hide the rotation that retired the key).
        at = seq if valid_at is None else valid_at
        if self._is_registered(st.id, key) and not self._allows(st.id, key, at):
            return ("retired_key", self._retired_message(seq, key))
        entry = st.key_entry(seq)
        current = entry.key
        if current is not None:
            if current == key:
                return None
            return (
                "key_mismatch",
                f"the checkpoint at seq {seq} is signed by key {key}, but the key in force is "
                f"{current}",
            )
        carried = st.carried_key == key
        if not carried and key in st.retired:
            return (
                "key_mismatch",
                f"the checkpoint at seq {seq} is signed by key {key}, which a key rotation retired",
            )
        if self.trusted is not None and not carried and not self._is_registered(st.id, key):
            return ("untrusted_key", f"key {key} is not registered for sensor {st.id}")
        entry.key = key
        st.keys_seen.add(key)
        return None

    def _state(self, sensor: str) -> _Sensor:
        st = self.sensors.get(sensor)
        if st is None:
            if len(self.sensors) >= MAX_SENSORS:
                raise VerifyInputError(f"more than {MAX_SENSORS} sensors in one export")
            st = _Sensor(sensor)
            self.sensors[sensor] = st
        return st

    # -- input ----------------------------------------------------------------------

    def push_oversized_line(self, line_no: int, length: int) -> None:
        """Record a line that was over the size limit (it was not read)."""
        self.lines += 1
        self._report(
            "line_too_long",
            line_no,
            None,
            None,
            None,
            f"line {line_no} is {length}+ bytes, over the limit; it was not read",
        )

    def push_line(self, line_no: int, raw: bytes) -> None:
        """Process one line (without its terminator)."""
        self.lines += 1
        if all(b in b" \t\r" for b in raw):
            return
        try:
            record = parse(raw)
        except JcsError as exc:
            self._malformed(line_no, str(exc))
            return
        if not isinstance(record, dict):
            self._malformed(line_no, "the line is not a JSON object")
            return
        if "type" in record:
            problems = (
                validate_checkpoint(record)
                if record.get("type") == "checkpoint"
                else ["unknown line type"]
            )
            if problems:
                self._malformed(line_no, "; ".join(problems))
                return
            self.checkpoints += 1
            self._push_checkpoint(line_no, record)
        else:
            problems = validate_event(record)
            if problems:
                self._malformed(line_no, "; ".join(problems))
                return
            self.events += 1
            self._push_event(line_no, record)

    def _malformed(self, line_no: int, why: str) -> None:
        self._report(
            "malformed_line",
            line_no,
            None,
            None,
            None,
            f"line {line_no} is not a valid event or checkpoint: {why}",
        )

    def _push_checkpoint(self, line: int, cp: dict[str, Any]) -> None:
        sensor: str = cp["sensor"]
        seq: int = cp["seq"]
        if not verify_checkpoint_signature(cp):
            self._report(
                "bad_signature",
                line,
                sensor,
                seq,
                None,
                f"the checkpoint at seq {seq} (line {line}): the signature does not verify",
            )
            return
        head = b64url_decode(cp["head"], length=32)
        key: str = cp["key"]
        st = self._state(sensor)
        out: list[_Out] = []
        if st.max_cp is not None:
            max_seq, max_head = st.max_cp
            if seq < max_seq:
                out.append(
                    (
                        "checkpoint_rollback",
                        seq,
                        None,
                        f"the checkpoint at seq {seq} (line {line}) comes after a checkpoint at "
                        f"seq {max_seq}",
                    )
                )
                self._flush(line, sensor, out)
                return
            if seq == max_seq:
                if head != max_head:
                    out.append(
                        (
                            "fork",
                            seq,
                            None,
                            f"two valid checkpoints sign different heads at seq {seq} "
                            f"(line {line}): the chain was forked",
                        )
                    )
                # Same head: a duplicate of a checkpoint already handled.
                self._flush(line, sensor, out)
                return
        st.max_cp = (seq, head)

        last_seq = st.last[0] if st.last is not None else None
        if last_seq is not None and seq <= last_seq:
            known = st.hash_at(seq)
            if known is None:
                out.append(
                    (
                        "limit_reached",
                        seq,
                        None,
                        f"the checkpoint at seq {seq} (line {line}) cannot be checked: it comes "
                        "after later events of another segment, or after too many unsigned events",
                    )
                )
            elif known != head:
                out.append(
                    (
                        "head_mismatch",
                        seq,
                        None,
                        f"the checkpoint at seq {seq} (line {line}) does not match the event at "
                        "that seq: the event or an earlier one was modified",
                    )
                )
            else:
                problem = self._check_key(st, seq, key)
                if problem is not None:
                    out.append((problem[0], seq, None, problem[1]))
                else:
                    st.checkpoints += 1
                    st.mark_signed(seq)
        elif len(st.pending) >= MAX_PENDING_CHECKPOINTS:
            if not st.pending_overflow:
                st.pending_overflow = True
                out.append(
                    (
                        "limit_reached",
                        seq,
                        None,
                        f"too many checkpoints ahead of their events (line {line}); some were "
                        "not checked",
                    )
                )
        else:
            st.pending.append(_Pending(seq, head, key, line))
        self._flush(line, sensor, out)

    def _push_event(self, line: int, event: dict[str, Any]) -> None:
        sensor: str = event["sensor"]
        m: int = event["seq"]
        prev = b64url_decode(event["prev"], length=32)
        st = self._state(sensor)
        out: list[_Out] = []

        # Anchor candidate: a valid checkpoint at m - 1 that arrived before its event.
        anchor = next((p for p in st.pending if m > 0 and p.seq == m - 1), None)
        new_segment = False
        anchored = False
        if st.last is not None and m <= st.last[0]:
            out.append(
                (
                    "out_of_order",
                    m,
                    None,
                    f"the event at seq {m} (line {line}) comes after seq {st.last[0]}: lines "
                    "were reordered, duplicated or inserted",
                )
            )
            self._flush(line, sensor, out)
            return
        if st.last is not None and m == st.last[0] + 1:
            if prev != st.last[1]:
                out.append(
                    (
                        "chain_broken",
                        m,
                        None,
                        f"the event at seq {m} (line {line}) does not link to seq {st.last[0]}: "
                        "one of them was modified, or an event was replaced",
                    )
                )
        else:
            # First event of the sensor, or a jump forward.
            new_segment = True
            hole_from = 0 if st.last is None else st.last[0] + 1
            if m == 0:
                if prev != ZERO_HASH:
                    out.append(
                        (
                            "chain_broken",
                            m,
                            None,
                            f"the event at seq 0 (line {line}) must have a zero prev",
                        )
                    )
            elif anchor is not None:
                anchored = True
                if prev != anchor.head:
                    out.append(
                        (
                            "chain_broken",
                            m,
                            None,
                            f"the event at seq {m} (line {line}) does not link to the checkpoint "
                            f"at seq {anchor.seq} (line {anchor.line})",
                        )
                    )
            if m > hole_from and (st.last is not None or not anchored):
                st.holes.append(_Hole(hole_from, m - 1, line, anchored))

        if new_segment:
            st.window.clear()
            st.window_start = m
            st.window_overflow = False
            st.segments.append(_Segment(m, m))
            st.carried_key = None if st.last is None else st.key_entry(st.last[0]).key
            st.key_history.append(_KeyEntry(max(m - int(anchored), 0)))
            if anchor is not None:
                problem = self._check_key(st, anchor.seq, anchor.key)
                if problem is not None:
                    out.append((problem[0], anchor.seq, None, problem[1]))
                else:
                    st.checkpoints += 1
                    st.segments[-1].signed_upto = anchor.seq
            # Checkpoints ahead of a hole can no longer be matched.
            st.pending = [p for p in st.pending if p.seq >= m]

        h = entry_hash(event)
        st.last = (m, h)
        if st.first_seq is None:
            st.first_seq = m
        st.events += 1
        if st.segments:
            st.segments[-1].end = m
        if is_best_effort(event.get("data")):
            st.best_effort += 1
            if st.first_best_effort is None:
                st.first_best_effort = (m, line)
        st.window.append(h)
        if len(st.window) > MAX_UNSIGNED_WINDOW:
            st.window.popleft()
            st.window_start += 1
            if not st.window_overflow:
                st.window_overflow = True
                out.append(
                    (
                        "limit_reached",
                        m,
                        None,
                        f"more than {MAX_UNSIGNED_WINDOW} events without a checkpoint at line "
                        f"{line}; older ones can no longer be checked",
                    )
                )

        kind = event["kind"]
        data: dict[str, Any] = event["data"]
        if kind == "sensor.gap":
            gap = _parse_gap(data, m)
            if isinstance(gap, str):
                out.append(
                    (
                        "malformed_gap_event",
                        m,
                        None,
                        f"the sensor.gap event at seq {m} (line {line}) is invalid: {gap}",
                    )
                )
            else:
                st.declared.append(
                    _Declared(gap[0], gap[1], sanitize_for_display(gap[2], 200), m, line)
                )
        elif kind == "sensor.key_rotated":
            if not verify_key_rotation(sensor, data):
                out.append(
                    (
                        "invalid_key_rotation",
                        m,
                        None,
                        f"the key rotation at seq {m} (line {line}) is invalid: bad keys or "
                        "signature",
                    )
                )
            else:
                problem = self._check_key(st, m, data["old_key"], valid_at=max(m - 1, 0))
                if problem is not None:
                    code = "invalid_key_rotation" if problem[0] == "key_mismatch" else problem[0]
                    out.append(
                        (code, m, None, f"the key rotation at seq {m} (line {line}): {problem[1]}")
                    )
                else:
                    st.key_history.append(_KeyEntry(m, data["new_key"]))
                    st.retired.add(data["old_key"])
                    st.keys_seen.add(data["new_key"])

        # Checkpoints that were waiting for this event.
        waiting = [p for p in st.pending if p.seq == m]
        st.pending = [p for p in st.pending if p.seq > m]
        for p in waiting:
            if p.head != h:
                out.append(
                    (
                        "head_mismatch",
                        m,
                        None,
                        f"the checkpoint at seq {m} (line {p.line}) does not match the event at "
                        f"line {line}: the event or an earlier one was modified",
                    )
                )
                continue
            problem = self._check_key(st, m, p.key)
            if problem is not None:
                out.append((problem[0], m, None, problem[1]))
            else:
                st.checkpoints += 1
                st.mark_signed(m)
        self._flush(line, sensor, out)

    # -- result -----------------------------------------------------------------------

    def finish(self) -> Report:
        """Run the end-of-export checks and build the report."""
        deferred: list[tuple[str, int | None, str, int | None, int | None, str]] = []
        reports: list[SensorReport] = []
        for sensor_id in sorted(self.sensors):
            st = self.sensors[sensor_id]
            reports.append(self._finish_sensor(sensor_id, st, deferred))
        for code, line, sensor_id, seq, to_seq, message in deferred:
            self._report(code, line, sensor_id, seq, to_seq, message)
        if self.events == 0:
            self._report("no_events", None, None, None, None, "the export contains no events")
        # Sorted by line (stable), findings without a line last.
        self.findings.sort(key=lambda f: (f.line is None, f.line or 0))
        if self.tampered:
            status = Status.TAMPERED
        elif self.incomplete:
            status = Status.INCOMPLETE
        else:
            status = Status.INTACT
        return Report(
            status=status,
            key_source=(
                "embedded"
                if self.trusted is None
                else "pinned_legacy"
                if self.legacy_keys
                else "pinned"
            ),
            lines=self.lines,
            events=self.events,
            checkpoints=self.checkpoints,
            tampered_findings=self.tampered,
            incomplete_findings=self.incomplete,
            sensors=reports,
            findings=self.findings,
            findings_omitted=self.omitted,
        )

    def _finish_sensor(
        self,
        sensor_id: str,
        st: _Sensor,
        deferred: list[tuple[str, int | None, str, int | None, int | None, str]],
    ) -> SensorReport:
        for d in st.declared:
            d.signed = any(
                s.start <= d.seq and s.signed_upto is not None and s.signed_upto >= d.seq
                for s in st.segments
            )
        signed_declared = sorted((d.start, d.end) for d in st.declared if d.signed)
        for d in st.declared:
            deferred.append(
                (
                    "declared_gap",
                    d.line,
                    sensor_id,
                    d.start,
                    d.end,
                    f"the sensor declared that {_seqs(d.start, d.end)} lost (reason: {d.reason})"
                    + ("" if d.signed else "; this declaration is not signed"),
                )
            )
        gaps: list[dict[str, Any]] = []
        for hole in st.holes:
            if _covered(signed_declared, hole.start, hole.end):
                kind = "declared"
            elif hole.anchored:
                kind = "anchored"
                deferred.append(
                    (
                        "unexplained_deletion",
                        hole.line,
                        sensor_id,
                        hole.start,
                        hole.end,
                        f"{_seqs(hole.start, hole.end)} removed between two signed segments (the "
                        "next one starts at a valid checkpoint) and no signed sensor.gap explains "
                        "it: unexplained deletion",
                    )
                )
            else:
                kind = "undeclared"
                deferred.append(
                    (
                        "undeclared_gap",
                        hole.line,
                        sensor_id,
                        hole.start,
                        hole.end,
                        f"{_seqs(hole.start, hole.end)} missing before line {hole.line} and "
                        "nothing signed explains it: deleted",
                    )
                )
            gaps.append({"from": hole.start, "to": hole.end, "kind": kind, "line": hole.line})
        unsigned: list[dict[str, int]] = []
        for seg in st.segments:
            start = seg.start if seg.signed_upto is None else max(seg.signed_upto + 1, seg.start)
            if start <= seg.end:
                unsigned.append({"from": start, "to": seg.end})
                deferred.append(
                    (
                        "unsigned_events",
                        None,
                        sensor_id,
                        start,
                        seg.end,
                        f"{_seqs(start, seg.end)} not covered by any valid checkpoint",
                    )
                )
        last = st.last[0] if st.last is not None else None
        for p in st.pending:
            # Signed checkpoints beyond the last event present.
            if self._is_registered(sensor_id, p.key) and not self._allows(sensor_id, p.key, p.seq):
                deferred.append(
                    (
                        "retired_key",
                        p.line,
                        sensor_id,
                        p.seq,
                        None,
                        self._retired_message(p.seq, p.key),
                    )
                )
                continue
            if self.trusted is not None and not (
                self._is_registered(sensor_id, p.key)
                or any(entry.key == p.key for entry in st.key_history)
            ):
                deferred.append(
                    (
                        "untrusted_key",
                        p.line,
                        sensor_id,
                        p.seq,
                        None,
                        f"key {p.key} is not registered for sensor {sensor_id}",
                    )
                )
                continue
            st.keys_seen.add(p.key)
            start = 0 if last is None else last + 1
            deferred.append(
                (
                    "missing_signed_events",
                    p.line,
                    sensor_id,
                    start,
                    p.seq,
                    f"the checkpoint at line {p.line} signs events up to seq {p.seq} but the "
                    f"export stops before seq {start}",
                )
            )
        if st.first_best_effort is not None:
            be_seq, be_line = st.first_best_effort
            deferred.append(
                (
                    "best_effort_capture",
                    be_line,
                    sensor_id,
                    be_seq,
                    None,
                    f"{st.best_effort} event(s) of this sensor, the first at seq {be_seq}, come "
                    "from a best-effort capture that can miss events without recording a "
                    "sensor.gap: the evidence is authentic but may be partial",
                )
            )
        signed = [s.signed_upto for s in st.segments if s.signed_upto is not None]
        return SensorReport(
            sensor=sensor_id,
            first_seq=st.first_seq,
            last_seq=last,
            events=st.events,
            checkpoints=st.checkpoints,
            last_signed_seq=max(signed) if signed else None,
            keys=sorted(st.keys_seen, key=_key_order),
            segments=[{"from": s.start, "to": s.end} for s in st.segments],
            gaps=gaps,
            declared_gaps=[
                {
                    "from": d.start,
                    "to": d.end,
                    "reason": d.reason,
                    "seq": d.seq,
                    "line": d.line,
                    "signed": d.signed,
                }
                for d in st.declared
            ],
            unsigned=unsigned,
            best_effort_events=st.best_effort,
        )


# --- line reading and entry points -------------------------------------------------------


def read_lines(
    source: IO[bytes], max_line_bytes: int = MAX_LINE_BYTES
) -> Iterator[tuple[int, bytes | int]]:
    """Yield ``(line_no, bytes)``, or ``(line_no, length)`` for a line over the limit.

    Lines end with ``\\n``; one trailing ``\\r`` is removed. An oversized line
    is skipped without being kept in memory.
    """
    line_no = 0
    while True:
        buf = bytearray()
        seen = 0
        anything = False
        while True:
            chunk = source.readline(65536)
            if not chunk:
                break
            anything = True
            found_nl = chunk.endswith(b"\n")
            if found_nl:
                chunk = chunk[:-1]
            if seen <= max_line_bytes:
                room = max_line_bytes + 1 - len(buf)
                buf += chunk[: max(room, 0)]
            seen += len(chunk)
            if found_nl:
                break
        if not anything:
            return
        line_no += 1
        if buf.endswith(b"\r") and seen <= max_line_bytes + 1:
            del buf[-1]
            seen -= 1
        yield (line_no, seen) if seen > max_line_bytes else (line_no, bytes(buf))


def _run(verifier: Verifier, items: Iterable[tuple[int, bytes | int]]) -> Report:
    try:
        for line_no, item in items:
            if isinstance(item, int):
                verifier.push_oversized_line(line_no, item)
            else:
                verifier.push_line(line_no, item)
    except VerifyInputError as exc:
        return Report.input_error(str(exc))
    except OSError as exc:
        return Report.input_error(f"cannot read input: {exc.strerror or exc}")
    return verifier.finish()


def verify_stream(
    source: IO[bytes],
    *,
    trusted_keys: TrustedKeys | None = None,
    max_findings: int = DEFAULT_MAX_FINDINGS,
    max_line_bytes: int = MAX_LINE_BYTES,
) -> Report:
    """Verify an export read from a binary stream."""
    verifier = Verifier(trusted_keys, max_findings=max_findings)
    return _run(verifier, read_lines(source, max_line_bytes))


def verify_file(
    path: str | os.PathLike[str],
    *,
    trusted_keys: TrustedKeys | None = None,
    max_findings: int = DEFAULT_MAX_FINDINGS,
    max_line_bytes: int = MAX_LINE_BYTES,
) -> Report:
    """Verify an export file. An unreadable file gives a report with status ``ERROR``."""
    name = os.fspath(path)
    if os.path.isdir(name):
        return Report.input_error(f"{name} is a directory")
    try:
        with open(name, "rb") as handle:
            return verify_stream(
                handle,
                trusted_keys=trusted_keys,
                max_findings=max_findings,
                max_line_bytes=max_line_bytes,
            )
    except OSError as exc:
        return Report.input_error(f"cannot open {name}: {exc.strerror}")


def verify_lines(
    lines: Iterable[bytes | str],
    *,
    trusted_keys: TrustedKeys | None = None,
    max_findings: int = DEFAULT_MAX_FINDINGS,
    max_line_bytes: int = MAX_LINE_BYTES,
) -> Report:
    """Verify an export given as an iterable of lines (a trailing ``\\n``/``\\r`` is removed)."""

    def items() -> Iterator[tuple[int, bytes | int]]:
        for line_no, raw in enumerate(lines, start=1):
            data = raw.encode("utf-8", "surrogatepass") if isinstance(raw, str) else bytes(raw)
            if data.endswith(b"\n"):
                data = data[:-1]
            if data.endswith(b"\r"):
                data = data[:-1]
            yield (line_no, len(data)) if len(data) > max_line_bytes else (line_no, data)

    return _run(Verifier(trusted_keys, max_findings=max_findings), items())


def _check_key_text(key: object) -> str:
    if not isinstance(key, str):
        raise ValueError("key must be a string")  # noqa: TRY004 - one error type for callers
    try:
        raw = b64url_decode(key, length=32)
    except EncodingError as exc:
        raise ValueError("a key is not base64url of 32 bytes") from exc
    if is_small_order_encoding(raw):
        raise ValueError("a key is a weak (small-order) Ed25519 key")
    return key


def _seq_member(entry: dict[str, Any], name: str, *, nullable: bool) -> int | None:
    if name not in entry:
        raise ValueError(f"{name} is required")
    value = entry[name]
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_SAFE:
        raise ValueError(f"{name} must be an integer from 0 to 2^53-1")
    return value


def load_trusted_keys(data: bytes) -> dict[str, list[str | KeyValidity]]:
    """Parse a keys file (SPEC §7).

    Version 2, ``{"v": 2, "sensors": {"<uuid>": [{"key", "from_seq", "until_seq"}]}}``,
    gives :class:`KeyValidity` entries. Version 1, ``{"sensors": {"<uuid>": ["<key>"]}}``,
    gives plain keys, valid at every position (reported as ``pinned_legacy``).
    Raises ``ValueError`` with a reason for anything else.
    """
    if len(data) > MAX_LINE_BYTES:
        raise ValueError(f"keys file is larger than {MAX_LINE_BYTES} bytes")
    try:
        root = parse(data)
    except JcsError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(root, dict):
        raise ValueError("expected a JSON object")  # noqa: TRY004 - one error type for callers
    if "v" in root:
        if root["v"] != 2 or isinstance(root["v"], bool):
            raise ValueError("unsupported keys file version")
        version = 2
    else:
        version = 1
    if set(root) - {"v"} != {"sensors"}:
        raise ValueError('expected {"v": 2, "sensors": {"<sensor uuid>": [...]}}')
    sensors = root["sensors"]
    if not isinstance(sensors, dict):
        raise ValueError("sensors must be an object")  # noqa: TRY004 - one error type for callers
    out: dict[str, list[str | KeyValidity]] = {}
    for sensor, keys in sensors.items():
        if not is_uuid_v7(sensor):
            raise ValueError("invalid sensor id")
        if not isinstance(keys, list):
            raise ValueError("keys must be an array")  # noqa: TRY004 - one error type for callers
        entries = out.setdefault(sensor, [])
        for key in keys:
            if version == 1:
                entries.append(_check_key_text(key))
                continue
            if not isinstance(key, dict) or set(key) != {"key", "from_seq", "until_seq"}:
                raise ValueError("a key must be an object with key, from_seq and until_seq")
            from_seq = _seq_member(key, "from_seq", nullable=False) or 0
            until_seq = _seq_member(key, "until_seq", nullable=True)
            if until_seq is not None and until_seq < from_seq:
                raise ValueError("until_seq must not be lower than from_seq")
            entries.append(KeyValidity(_check_key_text(key["key"]), from_seq, until_seq))
    return out


def _range(a: int, b: int) -> str:
    return str(a) if a == b else f"{a} to {b}"


_GAP_LABELS = {
    "anchored": "REMOVED between signed segments (unexplained deletion)",
    "declared": "lost, declared by the sensor",
    "undeclared": "DELETED (not declared)",
}


def describe(report: Report) -> str:
    """Human-readable report, close to the reference verifier's output."""
    if report.status is Status.ERROR:
        return f"ERROR: {report.error}"
    out = [
        {
            Status.INTACT: "INTACT: every event is present, linked and signed",
            Status.INCOMPLETE: (
                "INCOMPLETE: nothing was forged, but some evidence is missing or unsigned"
            ),
            Status.TAMPERED: "TAMPERED: the export was modified",
        }[report.status]
    ]
    first = report.first_tampered()
    if first is not None:
        out.append(f"First problem: {first.message}")
    out.append(
        f"\nRead {report.lines} lines: {report.events} events, {report.checkpoints} checkpoints, "
        f"{len(report.sensors)} sensor(s)."
    )
    for s in report.sensors:
        out.append(f"\nSensor {s.sensor}")
        if s.first_seq is not None and s.last_seq is not None:
            out.append(f"  events:      {s.events} (seq {_range(s.first_seq, s.last_seq)})")
            if s.first_seq > 0 and not any(g["from"] == 0 for g in s.gaps):
                out.append(
                    f"  starts at:   seq {s.first_seq}, anchored by a checkpoint (earlier events "
                    "are not in this export)"
                )
        else:
            out.append("  events:      none")
        signed = "nothing" if s.last_signed_seq is None else f"seq {s.last_signed_seq}"
        out.append(f"  signed up to: {signed}")
        out.append(f"  checkpoints: {s.checkpoints}")
        out.extend(f"  key:         {k}" for k in s.keys)
        out.extend(
            f"  gap:         seq {_range(g['from'], g['to'])} {_GAP_LABELS[g['kind']]}"
            for g in s.gaps
        )
        out.extend(
            f"  sensor.gap:  seq {_range(d['from'], d['to'])} lost ({d['reason']})"
            + ("" if d["signed"] else ", declaration not signed")
            for d in s.declared_gaps
        )
        out.extend(f"  unsigned:    seq {_range(u['from'], u['to'])}" for u in s.unsigned)
        if s.best_effort_events:
            out.append(
                f"  capture:     PARTIAL: {s.best_effort_events} event(s) from a best-effort "
                "capture that can miss events"
            )
    if report.findings:
        out.append("\nFindings:")
        for f in report.findings:
            where = "" if f.line is None else f"line {f.line}: "
            out.append(f"  [{f.severity}] {where}{f.code}: {f.message}")
        if report.findings_omitted:
            out.append(f"  … and {report.findings_omitted} more")
    if any(s.best_effort_events for s in report.sensors):
        out.append(
            "\nNote: some events come from a best-effort capture (for example the macOS "
            "sensor without Endpoint Security). They are authentic, but the sensor may have "
            "missed other activity without recording a gap: do not read this export as a "
            "complete record of that activity."
        )
    if report.key_source == "pinned_legacy":
        out.append(
            "\nNote: the keys file (version 1) has no validity periods: a key retired by a "
            "rotation that is not in this export would still be accepted. Use a version 2 "
            "keys file."
        )
    if report.key_source == "embedded":
        out.append(
            "\nNote: signatures were checked against the keys embedded in the export. "
            "Pass --keys with the sensors' registered keys to prove who signed them."
        )
    return "\n".join(out)


def report_json(report: Report) -> str:
    """The report as JSON, same shape as ``undenia-verify --json``."""
    return json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
