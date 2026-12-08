# SPDX-License-Identifier: Apache-2.0
"""Independent verification of a JSON Lines export (SPEC.md §7).

The verifier never trusts the export: every line is parsed with the strict
parser of :mod:`undenia.jcs`, every event is checked against SPEC.md §3, every
link against §4 and every checkpoint against §5.

Outcome (also the CLI exit code):

* ``0`` ok — every event is chained and covered by a trusted signed checkpoint;
* ``1`` incomplete — nothing contradicts the signatures, but some events are
  unsigned (tail), missing behind a signed boundary, or declared lost;
* ``2`` tampered — a hash, link, signature or structure check failed, or a fork;
* ``3`` input error — the file cannot be read or a line is not strict JSON.
"""

from __future__ import annotations

import enum
import itertools
import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import IO, Any

from .chain import ZERO_HASH, entry_hash, validate_event
from .checkpoint import validate_checkpoint, verify_checkpoint_signature, verify_key_rotation
from .encoding import EncodingError, b64url_decode, is_uuid_v7
from .jcs import JcsError, parse

__all__ = [
    "DEFAULT_MAX_LINE_BYTES",
    "Finding",
    "Report",
    "SensorReport",
    "Severity",
    "Status",
    "verify_file",
    "verify_lines",
]

DEFAULT_MAX_LINE_BYTES = 1024 * 1024
MAX_GAP_REASON_BYTES = 1024


class Status(enum.IntEnum):
    """Overall verdict; the value is the CLI exit code."""

    OK = 0
    INCOMPLETE = 1
    TAMPERED = 2
    ERROR = 3


class Severity(str, enum.Enum):
    """Severity of a single finding."""

    INFO = "info"
    INCOMPLETE = "incomplete"
    TAMPERED = "tampered"
    ERROR = "error"


_STATUS_OF = {
    Severity.INFO: Status.OK,
    Severity.INCOMPLETE: Status.INCOMPLETE,
    Severity.TAMPERED: Status.TAMPERED,
    Severity.ERROR: Status.ERROR,
}


@dataclass(frozen=True)
class Finding:
    """One observation of the verifier.

    ``code`` is stable and machine-readable; ``message`` is for humans.
    """

    code: str
    severity: Severity
    message: str
    line: int | None = None
    seq: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
        }
        if self.line is not None:
            out["line"] = self.line
        if self.seq is not None:
            out["seq"] = self.seq
        return out


@dataclass
class SensorReport:
    """Per-sensor summary required by SPEC.md §7 step 4."""

    sensor: str
    first_seq: int | None = None
    last_seq: int | None = None
    events: int = 0
    checkpoints: int = 0
    last_signed_seq: int | None = None
    gaps: list[tuple[int, int]] = field(default_factory=list)
    declared_gaps: list[dict[str, Any]] = field(default_factory=list)
    unsigned_tail: tuple[int, int] | None = None
    keys: list[str] = field(default_factory=list)
    keys_pinned: bool = False
    findings: list[Finding] = field(default_factory=list)

    @property
    def status(self) -> Status:
        return max((_STATUS_OF[f.severity] for f in self.findings), default=Status.OK)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sensor": self.sensor,
            "status": self.status.name.lower(),
            "first_seq": self.first_seq,
            "last_seq": self.last_seq,
            "events": self.events,
            "checkpoints": self.checkpoints,
            "last_signed_seq": self.last_signed_seq,
            "gaps": [{"from_seq": a, "to_seq": b} for a, b in self.gaps],
            "declared_gaps": self.declared_gaps,
            "unsigned_tail": (
                None
                if self.unsigned_tail is None
                else {"from_seq": self.unsigned_tail[0], "to_seq": self.unsigned_tail[1]}
            ),
            "keys": self.keys,
            "keys_pinned": self.keys_pinned,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass
class Report:
    """Result of verifying one export."""

    lines: int = 0
    sensors: list[SensorReport] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    @property
    def status(self) -> Status:
        statuses = [_STATUS_OF[f.severity] for f in self.findings]
        statuses.extend(s.status for s in self.sensors)
        return max(statuses, default=Status.OK)

    def all_findings(self) -> Iterator[Finding]:
        yield from self.findings
        for sensor in self.sensors:
            yield from sensor.findings

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.name.lower(),
            "exit_code": int(self.status),
            "lines": self.lines,
            "sensors": [s.to_dict() for s in self.sensors],
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass
class _Event:
    seq: int
    line: int
    hash: bytes
    prev: bytes
    kind: str
    data: Mapping[str, Any]


@dataclass
class _Checkpoint:
    seq: int
    line: int
    head: bytes
    key: str


@dataclass
class _Sensor:
    events: dict[int, _Event] = field(default_factory=dict)
    checkpoints: list[_Checkpoint] = field(default_factory=list)
    report: SensorReport | None = None


def _iter_lines(source: IO[bytes], max_line_bytes: int) -> Iterator[bytes | None]:
    """Yield raw lines; ``None`` stands for a line longer than ``max_line_bytes``."""
    while True:
        line = source.readline(max_line_bytes + 1)
        if not line:
            return
        if len(line) > max_line_bytes and not line.endswith(b"\n"):
            # Skip the rest of the oversized line without buffering it.
            while True:
                rest = source.readline(max_line_bytes + 1)
                if not rest or rest.endswith(b"\n"):
                    break
            yield None
            continue
        yield line


def verify_file(
    path: str | os.PathLike[str],
    *,
    trusted_keys: Mapping[str, Iterable[str]] | None = None,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
) -> Report:
    """Verify an export file. ``path`` ``"-"`` is not special here; see the CLI."""
    try:
        with open(path, "rb") as handle:
            return verify_stream(handle, trusted_keys=trusted_keys, max_line_bytes=max_line_bytes)
    except OSError as exc:
        report = Report()
        report.findings.append(
            Finding("unreadable_input", Severity.ERROR, f"cannot read export: {exc.strerror}")
        )
        return report


def verify_stream(
    source: IO[bytes],
    *,
    trusted_keys: Mapping[str, Iterable[str]] | None = None,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
) -> Report:
    """Verify an export read from a binary stream."""
    return verify_lines(
        _iter_lines(source, max_line_bytes),
        trusted_keys=trusted_keys,
        max_line_bytes=max_line_bytes,
    )


def verify_lines(
    lines: Iterable[bytes | str | None],
    *,
    trusted_keys: Mapping[str, Iterable[str]] | None = None,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
) -> Report:
    """Verify an export given as an iterable of JSON Lines.

    ``trusted_keys`` maps a sensor UUID to its registered public keys
    (base64url). Without it, the first valid checkpoint key of each sensor is
    trusted on first use and the report says ``keys_pinned: false``.
    """
    report = Report()
    sensors: dict[str, _Sensor] = {}
    for number, raw in enumerate(lines, start=1):
        report.lines = number
        _ingest_line(number, raw, max_line_bytes, report, sensors)

    if report.lines == 0 or (not sensors and not report.findings):
        report.findings.append(
            Finding("empty_export", Severity.ERROR, "export contains no records")
        )
        return report

    pinned = {k: set(v) for k, v in (trusted_keys or {}).items()}
    for sensor_id in sorted(sensors):
        state = sensors[sensor_id]
        sensor_report = state.report or SensorReport(sensor=sensor_id)
        _verify_sensor(sensor_id, state, sensor_report, pinned.get(sensor_id))
        report.sensors.append(sensor_report)
    for sensor_id in sorted(set(pinned) - set(sensors)):
        report.findings.append(
            Finding("sensor_absent", Severity.INFO, f"no record for pinned sensor {sensor_id}")
        )
    return report


def _ingest_line(
    number: int,
    raw: bytes | str | None,
    max_line_bytes: int,
    report: Report,
    sensors: dict[str, _Sensor],
) -> None:
    if raw is None or len(raw) > max_line_bytes:
        report.findings.append(
            Finding("line_too_long", Severity.ERROR, f"line exceeds {max_line_bytes} bytes", number)
        )
        return
    try:
        text = raw.decode("utf-8", errors="strict") if isinstance(raw, bytes) else raw
        if not text.strip(" \t\r\n"):
            return
        record = parse(text)
    except (JcsError, UnicodeDecodeError) as exc:
        report.findings.append(Finding("invalid_json", Severity.ERROR, str(exc), number))
        return
    if not isinstance(record, dict):
        report.findings.append(
            Finding("invalid_json", Severity.ERROR, "record is not a JSON object", number)
        )
        return

    sensor_id = record.get("sensor")
    if not is_uuid_v7(sensor_id):
        report.findings.append(
            Finding("invalid_record", Severity.TAMPERED, "record without a valid sensor id", number)
        )
        return
    assert isinstance(sensor_id, str)  # noqa: S101 - narrowed by is_uuid_v7
    state = sensors.setdefault(sensor_id, _Sensor())
    if state.report is None:
        state.report = SensorReport(sensor=sensor_id)
    sensor_report = state.report

    if "type" in record:
        problems = validate_checkpoint(record)
        if problems:
            sensor_report.findings.append(
                Finding("invalid_checkpoint", Severity.TAMPERED, "; ".join(problems), number)
            )
            return
        sensor_report.checkpoints += 1
        seq = record["seq"]
        assert isinstance(seq, int)  # noqa: S101
        if not verify_checkpoint_signature(record):
            sensor_report.findings.append(
                Finding(
                    "bad_signature",
                    Severity.TAMPERED,
                    "checkpoint signature is invalid",
                    number,
                    seq,
                )
            )
            return
        head = b64url_decode(str(record["head"]), length=32)
        state.checkpoints.append(_Checkpoint(seq, number, head, str(record["key"])))
        return

    problems = validate_event(record)
    if problems:
        seq_value = record.get("seq")
        sensor_report.findings.append(
            Finding(
                "invalid_event",
                Severity.TAMPERED,
                "; ".join(problems),
                number,
                seq_value if type(seq_value) is int else None,
            )
        )
        return
    seq = record["seq"]
    assert isinstance(seq, int)  # noqa: S101
    data = record["data"]
    assert isinstance(data, dict)  # noqa: S101
    event = _Event(
        seq=seq,
        line=number,
        hash=entry_hash(record),
        prev=b64url_decode(str(record["prev"]), length=32),
        kind=str(record["kind"]),
        data=data if record["kind"] in ("sensor.gap", "sensor.key_rotated") else {},
    )
    existing = state.events.get(seq)
    if existing is None:
        state.events[seq] = event
    elif existing.hash == event.hash:
        sensor_report.findings.append(
            Finding(
                "duplicate_event",
                Severity.INFO,
                f"event repeated (first on line {existing.line})",
                number,
                seq,
            )
        )
    else:
        sensor_report.findings.append(
            Finding(
                "fork",
                Severity.TAMPERED,
                f"two different events at the same seq (lines {existing.line} and {number})",
                number,
                seq,
            )
        )


def _runs(events: dict[int, _Event]) -> list[list[_Event]]:
    """Split events into maximal runs of consecutive ``seq``."""
    runs: list[list[_Event]] = []
    for seq in sorted(events):
        if runs and runs[-1][-1].seq + 1 == seq:
            runs[-1].append(events[seq])
        else:
            runs.append([events[seq]])
    return runs


def _gap_range(event: _Event) -> tuple[int, int] | None:
    """``(from_seq, to_seq)`` of a well-formed ``sensor.gap`` event, else ``None``."""
    lo, hi, reason = (event.data.get(k) for k in ("from_seq", "to_seq", "reason"))
    if (
        type(lo) is int
        and type(hi) is int
        and isinstance(reason, str)
        and 0 <= lo <= hi <= event.seq
        and len(reason.encode("utf-8")) <= MAX_GAP_REASON_BYTES
    ):
        return lo, hi
    return None


def _verify_sensor(
    sensor_id: str,
    state: _Sensor,
    rep: SensorReport,
    pinned: set[str] | None,
) -> None:
    events = state.events
    rep.events = len(events)
    if events:
        rep.first_seq = min(events)
        rep.last_seq = max(events)
    elif state.checkpoints:
        rep.findings.append(
            Finding(
                "no_events",
                Severity.INCOMPLETE,
                "the export holds checkpoints but no event for this sensor",
            )
        )

    # --- Checkpoint ordering and forks (SPEC.md §5) -------------------------
    max_seq_by_key: dict[str, int] = {}
    head_at: dict[int, bytes] = {}
    for cp in state.checkpoints:
        previous = max_seq_by_key.get(cp.key)
        if previous is not None and cp.seq < previous:
            rep.findings.append(
                Finding(
                    "checkpoint_regression",
                    Severity.TAMPERED,
                    f"checkpoint seq {cp.seq} is lower than an earlier checkpoint "
                    f"({previous}) of the same key",
                    cp.line,
                    cp.seq,
                )
            )
        max_seq_by_key[cp.key] = max(cp.seq, previous if previous is not None else cp.seq)
        known = head_at.get(cp.seq)
        if known is not None and known != cp.head:
            rep.findings.append(
                Finding(
                    "fork",
                    Severity.TAMPERED,
                    "two signed checkpoints disagree on the head at this seq",
                    cp.line,
                    cp.seq,
                )
            )
        head_at.setdefault(cp.seq, cp.head)

    # --- Heads must match the computed entry hashes -------------------------
    good_checkpoints: list[_Checkpoint] = []
    last_event_seq = rep.last_seq
    for cp in state.checkpoints:
        event = events.get(cp.seq)
        if event is not None:
            if event.hash != cp.head:
                rep.findings.append(
                    Finding(
                        "head_mismatch",
                        Severity.TAMPERED,
                        "checkpoint head differs from the computed entry hash",
                        cp.line,
                        cp.seq,
                    )
                )
                continue
        elif last_event_seq is not None and cp.seq > last_event_seq:
            rep.findings.append(
                Finding(
                    "missing_signed_events",
                    Severity.INCOMPLETE,
                    f"a signed checkpoint covers seq {cp.seq} but the export stops at "
                    f"{last_event_seq}",
                    cp.line,
                    cp.seq,
                )
            )
        good_checkpoints.append(cp)

    # --- Chain links (SPEC.md §4) and gaps (§7) -----------------------------
    runs = _runs(events)
    for run in runs:
        for before, after in itertools.pairwise(run):
            if after.prev != before.hash:
                rep.findings.append(
                    Finding(
                        "chain_break",
                        Severity.TAMPERED,
                        "prev does not match the entry hash of the previous event",
                        after.line,
                        after.seq,
                    )
                )

    declared: list[tuple[int, int]] = []
    for event in sorted(events.values(), key=lambda e: e.seq):
        if event.kind != "sensor.gap":
            continue
        gap_range = _gap_range(event)
        if gap_range is None:
            rep.findings.append(
                Finding(
                    "invalid_gap_event",
                    Severity.TAMPERED,
                    "sensor.gap needs integers from_seq <= to_seq <= its own seq and a "
                    "reason of at most 1024 bytes",
                    event.line,
                    event.seq,
                )
            )
        else:
            declared.append(gap_range)
    anchors = {cp.seq: cp for cp in good_checkpoints}
    for index, run in enumerate(runs):
        first = run[0]
        if first.seq == 0:
            if first.prev != ZERO_HASH:
                rep.findings.append(
                    Finding(
                        "bad_genesis",
                        Severity.TAMPERED,
                        "the first event of the chain must have a zero prev",
                        first.line,
                        first.seq,
                    )
                )
            continue
        anchor = anchors.get(first.seq - 1)
        anchored = anchor is not None and anchor.head == first.prev
        if anchor is not None and not anchored:
            rep.findings.append(
                Finding(
                    "chain_break",
                    Severity.TAMPERED,
                    f"prev does not match the signed head at seq {first.seq - 1}",
                    first.line,
                    first.seq,
                )
            )
        if index == 0:
            if not anchored:
                rep.findings.append(
                    Finding(
                        "unanchored_start",
                        Severity.INCOMPLETE,
                        f"export starts at seq {first.seq} without a checkpoint at {first.seq - 1}",
                        first.line,
                        first.seq,
                    )
                )
            continue
        gap = (runs[index - 1][-1].seq + 1, first.seq - 1)
        rep.gaps.append(gap)
        is_declared = any(lo <= gap[0] and gap[1] <= hi for lo, hi in declared)
        if anchored or is_declared:
            rep.findings.append(
                Finding(
                    "gap",
                    Severity.INCOMPLETE,
                    f"events {gap[0]}…{gap[1]} are missing ("
                    + (
                        "declared by the sensor"
                        if is_declared
                        else "bounded by a signed checkpoint"
                    )
                    + ")",
                    first.line,
                    first.seq,
                )
            )
        elif anchor is None:
            rep.findings.append(
                Finding(
                    "undeclared_gap",
                    Severity.TAMPERED,
                    f"events {gap[0]}…{gap[1]} are missing and the gap is neither declared "
                    "nor bounded by a signed checkpoint",
                    first.line,
                    first.seq,
                )
            )

    for event in sorted(events.values(), key=lambda e: e.seq):
        if event.kind == "sensor.gap" and _gap_range(event) is not None:
            rep.declared_gaps.append(
                {
                    "seq": event.seq,
                    **{k: event.data.get(k) for k in ("from_seq", "to_seq", "reason")},
                }
            )
            rep.findings.append(
                Finding(
                    "declared_gap",
                    Severity.INCOMPLETE,
                    "the sensor declared lost events",
                    event.line,
                    event.seq,
                )
            )

    # --- Key trust and signature coverage -----------------------------------
    rep.keys_pinned = pinned is not None
    trusted: set[str]
    if pinned is not None:
        trusted = set(pinned)
    elif good_checkpoints:
        trusted = {good_checkpoints[0].key}
        rep.findings.append(
            Finding(
                "key_not_pinned",
                Severity.INFO,
                "no registered key given; the first checkpoint key is trusted on first use",
            )
        )
    else:
        trusted = set()

    for rot in sorted(
        (e for e in events.values() if e.kind == "sensor.key_rotated"), key=lambda e: e.seq
    ):
        if not verify_key_rotation(sensor_id, rot.data):
            rep.findings.append(
                Finding(
                    "bad_rotation_signature",
                    Severity.TAMPERED,
                    "sensor.key_rotated is not validly signed by old_key",
                    rot.line,
                    rot.seq,
                )
            )
        elif rot.data["old_key"] in trusted:
            trusted.add(str(rot.data["new_key"]))
    covered = _coverage(runs, good_checkpoints, trusted)

    rep.keys = sorted({cp.key for cp in state.checkpoints})
    for cp in good_checkpoints:
        if cp.key not in trusted:
            rep.findings.append(
                Finding(
                    "untrusted_key",
                    Severity.INCOMPLETE,
                    "checkpoint signed by a key that is not registered for this sensor",
                    cp.line,
                    cp.seq,
                )
            )

    signed = [
        cp.seq
        for cp in good_checkpoints
        if cp.key in trusted and (cp.seq in events or cp.seq in anchors)
    ]
    rep.last_signed_seq = max(signed) if signed else None

    for index, run in enumerate(runs):
        groups: list[list[int]] = []
        for event in run:
            if event.seq in covered:
                continue
            if groups and groups[-1][-1] + 1 == event.seq:
                groups[-1].append(event.seq)
            else:
                groups.append([event.seq])
        for group in groups:
            lo, hi = group[0], group[-1]
            if index == len(runs) - 1 and hi == run[-1].seq:
                rep.unsigned_tail = (lo, hi)
                code = "unsigned_tail"
            else:
                code = "unsigned_events"
            rep.findings.append(
                Finding(
                    code,
                    Severity.INCOMPLETE,
                    f"events {lo}…{hi} are not covered by a trusted signed checkpoint",
                    None,
                    lo,
                )
            )


def _coverage(
    runs: list[list[_Event]], checkpoints: list[_Checkpoint], trusted: set[str]
) -> set[int]:
    """Sequence numbers of events covered by a trusted checkpoint through an intact chain."""
    signed_heads: dict[int, bytes] = {}
    for cp in checkpoints:
        if cp.key in trusted:
            signed_heads[cp.seq] = cp.head
    covered: set[int] = set()
    for run in runs:
        # Find the last event of the run whose hash is signed, then walk back
        # while the links hold.
        end = None
        for position in range(len(run) - 1, -1, -1):
            if signed_heads.get(run[position].seq) == run[position].hash:
                end = position
                break
        if end is None:
            continue
        position = end
        covered.add(run[position].seq)
        while position > 0 and run[position].prev == run[position - 1].hash:
            position -= 1
            covered.add(run[position].seq)
    return covered


def describe(report: Report) -> str:
    """Human-readable summary of a report."""
    lines = [f"status: {report.status.name.lower()} (exit {int(report.status)})"]
    for finding in report.findings:
        where = f" line {finding.line}" if finding.line is not None else ""
        lines.append(f"  [{finding.severity.value}] {finding.code}{where}: {finding.message}")
    for sensor in report.sensors:
        lines.append(f"sensor {sensor.sensor}: {sensor.status.name.lower()}")
        lines.append(
            f"  events {sensor.events} (seq {sensor.first_seq} … {sensor.last_seq}), "
            f"checkpoints {sensor.checkpoints}, last signed seq {sensor.last_signed_seq}"
        )
        if sensor.unsigned_tail is not None:
            lines.append(f"  unsigned tail: {sensor.unsigned_tail[0]} … {sensor.unsigned_tail[1]}")
        for gap in sensor.gaps:
            lines.append(f"  gap: {gap[0]} … {gap[1]}")
        lines.append(
            "  keys: "
            + (", ".join(sensor.keys) or "none")
            + ("" if sensor.keys_pinned else " (not pinned)")
        )
        for finding in sensor.findings:
            places = []
            if finding.line is not None:
                places.append(f"line {finding.line}")
            if finding.seq is not None:
                places.append(f"seq {finding.seq}")
            suffix = f" ({', '.join(places)})" if places else ""
            lines.append(f"  [{finding.severity.value}] {finding.code}{suffix}: {finding.message}")
    return "\n".join(lines)


def parse_key_spec(spec: str) -> tuple[str, str]:
    """Parse ``SENSOR=KEY`` (both validated) for the CLI and configuration files."""
    sensor, sep, key = spec.partition("=")
    if not sep or not is_uuid_v7(sensor):
        raise ValueError("expected SENSOR_UUID=BASE64URL_PUBLIC_KEY")
    try:
        b64url_decode(key, length=32)
    except EncodingError as exc:
        raise ValueError("public key must be base64url of 32 bytes") from exc
    return sensor, key
