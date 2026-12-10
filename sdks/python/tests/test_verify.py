# SPDX-License-Identifier: Apache-2.0
"""Export verification (SPEC.md §7): intact, incomplete, tampered and input errors."""

from __future__ import annotations

import copy
import io
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from undenia.chain import ChainWriter, entry_hash, entry_hash_b64
from undenia.checkpoint import public_key_b64, sign_checkpoint, sign_key_rotation
from undenia.encoding import b64url_decode, b64url_encode
from undenia.jcs import canonicalize_str
from undenia.verify import (
    MAX_PENDING_CHECKPOINTS,
    MAX_SENSORS,
    REPORT_FORMAT,
    KeyValidity,
    Report,
    Status,
    Verifier,
    describe,
    is_best_effort,
    is_empty,
    load_trusted_keys,
    read_lines,
    report_json,
    sanitize_for_display,
    verify_file,
    verify_lines,
    verify_stream,
)

from conftest import Export, build_export


def run(records: list[dict[str, Any]], **kwargs: Any) -> Report:
    return verify_lines([canonicalize_str(r) for r in records], **kwargs)


def is_cp(record: dict[str, Any]) -> bool:
    return "type" in record


def test_intact_export(export10: Export) -> None:
    report = verify_lines(export10.lines())
    assert report.status is Status.INTACT, describe(report)
    assert report.codes == []
    (sensor,) = report.sensors
    assert (sensor.first_seq, sensor.last_seq, sensor.events, sensor.checkpoints) == (0, 9, 10, 2)
    assert sensor.last_signed_seq == 9
    assert sensor.segments == [{"from": 0, "to": 9}]
    assert sensor.unsigned == []
    assert sensor.gaps == []
    assert sensor.keys == [export10.public_key]
    data = report.to_dict()
    assert data["format"] == REPORT_FORMAT
    assert data["status"] == "intact"
    assert data["key_source"] == "embedded"
    assert (data["lines"], data["events"], data["checkpoints"]) == (12, 10, 2)
    assert json.loads(report_json(report)) == data
    assert "INTACT" in describe(report)
    assert "--keys" in describe(report)


def test_pinned_keys(export10: Export) -> None:
    report = verify_lines(
        export10.lines(), trusted_keys={export10.sensor: [KeyValidity(export10.public_key)]}
    )
    assert report.status is Status.INTACT
    assert report.key_source == "pinned"
    assert "--keys" not in describe(report)
    # Plain keys carry no validity period (keys file version 1).
    report = verify_lines(export10.lines(), trusted_keys={export10.sensor: [export10.public_key]})
    assert report.status is Status.INTACT
    assert report.key_source == "pinned_legacy"
    assert "version 2" in describe(report)
    # Outside its period, a registered key is refused.
    report = verify_lines(
        export10.lines(),
        trusted_keys={export10.sensor: [KeyValidity(export10.public_key, 0, 3)]},
    )
    assert report.status is Status.TAMPERED
    assert "retired_key" in report.codes
    other = public_key_b64(Ed25519PrivateKey.generate())
    report = verify_lines(export10.lines(), trusted_keys={export10.sensor: [other]})
    assert report.status is Status.TAMPERED
    assert report.codes == ["unsigned_events", "untrusted_key"]


def test_formatting_blank_lines_and_crlf(export10: Export) -> None:
    lines = [json.dumps(r, separators=(", ", ": ")) + "\r\n" for r in export10.records]
    assert verify_lines([*lines, "", " \t"]).status is Status.INTACT


def test_lines_must_be_in_order(export10: Export) -> None:
    events = [line for line in export10.lines() if '"type"' not in line]
    cps = [line for line in export10.lines() if '"type"' in line]
    report = verify_lines(list(reversed(events)) + cps)
    assert report.status is Status.TAMPERED
    assert "out_of_order" in report.codes


def test_unsigned_tail_is_incomplete() -> None:
    report = verify_lines(build_export(10, checkpoints_at=[5]).lines())
    assert report.status is Status.INCOMPLETE
    assert report.codes == ["unsigned_events"]
    assert report.sensors[0].unsigned == [{"from": 6, "to": 9}]
    assert report.sensors[0].last_signed_seq == 5
    assert "INCOMPLETE" in describe(report)


def test_no_checkpoint_is_incomplete() -> None:
    report = verify_lines(build_export(3).lines())
    assert report.status is Status.INCOMPLETE
    assert report.sensors[0].unsigned == [{"from": 0, "to": 2}]
    assert report.sensors[0].last_signed_seq is None


@pytest.mark.parametrize("member", ["data", "kind", "time", "agent", "id"])
def test_modified_event_breaks_the_chain(export10: Export, member: str) -> None:
    records = copy.deepcopy(export10.records)
    values: dict[str, Any] = {
        "data": {"pid": 1, "code": 1},
        "kind": "process.exec",
        "time": "2026-12-08T16:21:59.000000000Z",
        "agent": {"id": "other", "name": ""},
        "id": "01938a8e-6b5c-7c3a-9f1e-2d4b6a8c0e1f",
    }
    records[2][member] = values[member]
    report = run(records)
    assert report.status is Status.TAMPERED
    assert report.codes == ["chain_broken"]
    first = report.first_tampered()
    assert first is not None
    assert (first.line, first.seq) == (4, 3)


def test_recomputed_chain_breaks_the_signature(export10: Export) -> None:
    events = copy.deepcopy([r for r in export10.records if not is_cp(r)])
    events[2]["data"] = {"pid": 666, "code": 0}
    for i in range(3, len(events)):
        events[i]["prev"] = entry_hash_b64(events[i - 1])
    records = [*events[:5], export10.records[5], *events[5:], export10.records[11]]
    report = run(records)
    assert report.status is Status.TAMPERED
    assert "head_mismatch" in report.codes


def test_deleted_event_is_tampered(export10: Export) -> None:
    report = run([r for r in export10.records if is_cp(r) or r["seq"] != 6])
    assert report.status is Status.TAMPERED
    assert "undeclared_gap" in report.codes
    assert report.sensors[0].gaps == [{"from": 6, "to": 6, "kind": "undeclared", "line": 8}]
    assert "DELETED" in describe(report)


def test_reordered_inserted_and_duplicated(export10: Export) -> None:
    records = copy.deepcopy(export10.records)
    records[2], records[3] = records[3], records[2]
    assert "out_of_order" in run(records).codes
    fake = copy.deepcopy(export10.records[0])
    fake["seq"] = 10
    assert run([*export10.records, fake]).codes == ["chain_broken", "unsigned_events"]
    assert run([*export10.records, export10.records[3]]).codes == ["out_of_order"]


def test_bad_signature(export10: Export) -> None:
    records = copy.deepcopy(export10.records)
    records[5]["sig"] = b64url_encode(bytes(64))
    report = run(records)
    assert report.status is Status.TAMPERED
    assert report.codes == ["bad_signature"]  # the checkpoint at 9 still covers 0..9


def test_fork_and_rollback() -> None:
    key = Ed25519PrivateKey.generate()
    export = build_export(6, checkpoints_at=[2, 5], key=key)
    forged = sign_checkpoint(key, sensor=export.sensor, seq=5, head=b"\x07" * 32)
    assert run([*export.records, forged]).codes == ["fork"]
    assert run([*export.records, export.records[-1]]).status is Status.INTACT
    early = sign_checkpoint(key, sensor=export.sensor, seq=1, head=entry_hash(export.records[1]))
    assert run([*export.records, early]).codes == ["checkpoint_rollback"]


def test_anchored_segment() -> None:
    export = build_export(10, checkpoints_at=[4, 9])
    segment = [r for r in export.records if r["seq"] >= 5 or (is_cp(r) and r["seq"] == 4)]
    report = run(segment)
    assert report.status is Status.INTACT, describe(report)
    assert report.sensors[0].first_seq == 5
    assert "anchored by a checkpoint" in describe(report)
    broken = copy.deepcopy(segment)
    broken[1]["prev"] = "B" + "A" * 42
    assert run(broken).codes == ["chain_broken"]


def test_unanchored_segment_is_tampered() -> None:
    export = build_export(10, checkpoints_at=[9])
    report = run([r for r in export.records if r["seq"] >= 5])
    assert report.status is Status.TAMPERED
    assert report.codes == ["undeclared_gap"]


def test_range_removed_between_anchored_segments_is_tampered() -> None:
    export = build_export(10, checkpoints_at=[2, 6, 9])
    report = run([r for r in export.records if is_cp(r) or r["seq"] not in (4, 5, 6)])
    assert report.status is Status.TAMPERED, describe(report)
    assert report.codes == ["unexplained_deletion", "unsigned_events"]
    assert "unexplained deletion" in describe(report)
    assert report.sensors[0].gaps == [{"from": 4, "to": 6, "kind": "anchored", "line": 7}]
    assert report.sensors[0].unsigned == [{"from": 3, "to": 3}]


def test_declared_gap_without_hole() -> None:
    export = build_export(
        6,
        checkpoints_at=[5],
        kinds={3: ("sensor.gap", {"from_seq": 3, "to_seq": 3, "reason": "buffer_overflow"})},
    )
    report = verify_lines(export.lines())
    assert report.status is Status.INCOMPLETE
    assert report.codes == ["declared_gap"]
    assert report.sensors[0].declared_gaps == [
        {"from": 3, "to": 3, "reason": "buffer_overflow", "seq": 3, "line": 4, "signed": True}
    ]
    assert "sensor.gap" in describe(report)


def test_signed_declared_gap_explains_a_hole() -> None:
    export = build_export(
        8,
        checkpoints_at=[2, 7],
        kinds={6: ("sensor.gap", {"from_seq": 4, "to_seq": 5, "reason": "crash"})},
    )
    report = run([r for r in export.records if is_cp(r) or r["seq"] not in (4, 5)])
    assert report.status is Status.INCOMPLETE, describe(report)
    assert report.codes == ["declared_gap", "unsigned_events"]
    assert report.sensors[0].gaps[0]["kind"] == "declared"


def test_unsigned_declaration_does_not_explain_a_hole() -> None:
    export = build_export(
        8,
        checkpoints_at=[2],
        kinds={6: ("sensor.gap", {"from_seq": 4, "to_seq": 5, "reason": "crash"})},
    )
    report = run([r for r in export.records if is_cp(r) or r["seq"] not in (4, 5)])
    assert report.status is Status.TAMPERED
    assert "undeclared_gap" in report.codes
    assert report.sensors[0].declared_gaps[0]["signed"] is False
    assert "not signed" in describe(report)


def test_malformed_gap_event_is_incomplete() -> None:
    export = build_export(
        4,
        checkpoints_at=[3],
        kinds={1: ("sensor.gap", {"from_seq": 5, "to_seq": 6, "reason": "after itself"})},
    )
    report = verify_lines(export.lines())
    assert report.codes == ["malformed_gap_event"]
    assert report.status is Status.INCOMPLETE
    for data in (
        {"from_seq": "1", "to_seq": 1, "reason": "x"},
        {"from_seq": 1, "to_seq": 1, "reason": 3},
        {"from_seq": 1, "to_seq": 0, "reason": "x"},
        {"from_seq": 0, "to_seq": 0, "reason": "x" * 1025},
    ):
        bad = build_export(2, checkpoints_at=[1], kinds={1: ("sensor.gap", data)})
        assert verify_lines(bad.lines()).codes == ["malformed_gap_event"]


def test_truncated_after_checkpoint() -> None:
    export = build_export(10, checkpoints_at=[4, 9])
    report = run([r for r in export.records if is_cp(r) or r["seq"] <= 7])
    assert report.status is Status.INCOMPLETE
    assert report.codes == ["missing_signed_events", "unsigned_events"]


def test_bad_genesis() -> None:
    records = copy.deepcopy(build_export(3, checkpoints_at=[2]).records)
    records[0]["prev"] = "B" + "A" * 42
    assert "chain_broken" in run(records).codes


def test_malformed_lines() -> None:
    export = build_export(3, checkpoints_at=[2])
    records = copy.deepcopy(export.records)
    records[1]["extra"] = 1
    report = run(records)
    assert report.status is Status.TAMPERED
    assert report.codes == ["malformed_line", "undeclared_gap", "unsigned_events"]
    for bad in ["{oops", "[1]", '{"seq":1.0}', '{"type":"other"}', '{"sensor":"x"}']:
        assert verify_lines([bad]).codes == ["malformed_line", "no_events"]
    assert verify_lines([b'{"a":"\xff"}']).codes == ["malformed_line", "no_events"]
    cp = copy.deepcopy(export.records[-1])
    cp["type"] = "other"
    assert "malformed_line" in run([*export.records, cp]).codes


def test_empty_and_oversized() -> None:
    report = verify_lines([])
    assert report.status is Status.INCOMPLETE
    assert report.codes == ["no_events"]
    assert is_empty(report)
    assert is_empty(verify_lines(["", " "]))
    oversized = verify_lines(["x" * 2000], max_line_bytes=1024)
    assert oversized.codes == ["line_too_long", "no_events"]
    assert not is_empty(oversized)
    assert "line_too_long" in verify_lines(["é" * 600], max_line_bytes=1024).codes


def test_read_lines_like_the_reference() -> None:
    def lines(data: bytes, limit: int) -> list[tuple[int, bytes | int]]:
        return list(read_lines(io.BytesIO(data), limit))

    assert lines(b"ab\ncd\r\n\nxyzxyz\nlast", 4) == [
        (1, b"ab"),
        (2, b"cd"),
        (3, b""),
        (4, 6),
        (5, b"last"),
    ]
    assert lines(b"", 4) == []
    assert lines(b"a\n", 4) == [(1, b"a")]
    assert lines(b"abcd\r\n", 4) == [(1, b"abcd")]
    assert lines(b"abcde\n", 4) == [(1, 5)]
    assert lines(b"x" * 200_000 + b"\nok", 1024) == [(1, 200_000), (2, b"ok")]


def test_stream_file_and_errors(tmp_path: Path, export10: Export) -> None:
    payload = ("\n".join(export10.lines()) + "\n").encode()
    assert verify_stream(io.BytesIO(payload)).status is Status.INTACT
    path = tmp_path / "export.jsonl"
    path.write_bytes(payload)
    assert verify_file(path).status is Status.INTACT
    missing = verify_file(tmp_path / "missing.jsonl")
    assert missing.status is Status.ERROR
    assert missing.exit_code == 3
    assert missing.to_dict() == {"format": REPORT_FORMAT, "status": "error", "error": missing.error}
    assert "ERROR" in describe(missing)
    assert verify_file(tmp_path).status is Status.ERROR
    report = verify_stream(io.BytesIO(b"x" * 5000 + b"\n" + payload), max_line_bytes=4096)
    assert report.codes == ["line_too_long"]
    assert report.sensors[0].events == 10

    class Broken(io.RawIOBase):
        def readable(self) -> bool:
            return True

        def readinto(self, buffer: Any) -> int:
            raise OSError(5, "I/O error")

    assert verify_stream(io.BufferedReader(Broken())).status is Status.ERROR


def test_key_rotation() -> None:
    old = Ed25519PrivateKey.generate()
    new = Ed25519PrivateKey.generate()
    writer = ChainWriter()
    records: list[dict[str, Any]] = []
    for i in range(6):
        if i == 2:
            data = sign_key_rotation(old, sensor=writer.sensor, new_key=new.public_key())
            records.append(writer.append("sensor.key_rotated", data, agent_id="sensor"))
        else:
            records.append(writer.append("process.exit", {"pid": i, "code": 0}, agent_id="a"))
        if i == 1:
            records.append(sign_checkpoint(old, sensor=writer.sensor, seq=1, head=writer.head))
        if i == 5:
            records.append(sign_checkpoint(new, sensor=writer.sensor, seq=5, head=writer.head))
    pinned = {writer.sensor: [public_key_b64(old)]}
    report = run(records, trusted_keys=pinned)
    assert report.status is Status.INTACT, describe(report)
    assert report.sensors[0].keys == sorted(
        [public_key_b64(old), public_key_b64(new)], key=b64url_decode
    )
    assert run(records).status is Status.INTACT
    other = {writer.sensor: [public_key_b64(Ed25519PrivateKey.generate())]}
    assert "untrusted_key" in run(records, trusted_keys=other).codes
    # The new key is in force from the rotation on: the old key may no longer sign.
    late = sign_checkpoint(old, sensor=writer.sensor, seq=5, head=writer.head)
    assert run([*records[:-1], late]).codes == ["key_mismatch", "unsigned_events"]


def test_rotation_from_a_key_not_in_force() -> None:
    first, second, third = (Ed25519PrivateKey.generate() for _ in range(3))
    writer = ChainWriter()
    records = [writer.append("process.exit", {"pid": 0, "code": 0}, agent_id="a")]
    records.append(sign_checkpoint(first, sensor=writer.sensor, seq=0, head=writer.head))
    data = sign_key_rotation(second, sensor=writer.sensor, new_key=third.public_key())
    records.append(writer.append("sensor.key_rotated", data, agent_id="s"))
    assert "invalid_key_rotation" in run(records).codes


def test_forged_rotation() -> None:
    old = Ed25519PrivateKey.generate()
    attacker = Ed25519PrivateKey.generate()
    forged_data = {
        "old_key": public_key_b64(old),
        "new_key": public_key_b64(attacker),
        "sig_by_old": b64url_encode(bytes(64)),
    }
    export = build_export(
        4, checkpoints_at=[3], key=attacker, kinds={1: ("sensor.key_rotated", forged_data)}
    )
    report = verify_lines(export.lines(), trusted_keys={export.sensor: [public_key_b64(old)]})
    assert report.status is Status.TAMPERED
    assert {"invalid_key_rotation", "untrusted_key"} <= set(report.codes)


def test_two_sensors_interleaved() -> None:
    a = build_export(3, checkpoints_at=[2])
    b = build_export(4, checkpoints_at=[1])
    lines = [x for pair in zip(a.lines(), b.lines(), strict=False) for x in pair]
    lines += b.lines()[len(a.lines()) :]
    report = verify_lines(lines)
    assert [s.sensor for s in report.sensors] == sorted([a.sensor, b.sensor])
    assert report.status is Status.INCOMPLETE  # b has an unsigned tail


def test_checkpoints_without_events() -> None:
    export = build_export(3, checkpoints_at=[2])
    report = run([export.records[-1]])
    assert report.codes == ["missing_signed_events", "no_events"]
    assert not is_empty(report)
    other = public_key_b64(Ed25519PrivateKey.generate())
    pinned = run([export.records[-1]], trusted_keys={export.sensor: [other]})
    assert "untrusted_key" in pinned.codes


def test_finding_limit_and_sensor_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = build_export(1).lines()
    report = verify_lines(lines * 3, max_findings=1)
    assert len(report.findings) == 1
    assert report.findings_omitted == 2
    assert "… and 2 more" in describe(report)
    monkeypatch.setattr("undenia.verify.MAX_SENSORS", 1)
    two = verify_lines(build_export(1).lines() + build_export(1).lines())
    assert two.status is Status.ERROR
    assert MAX_SENSORS == 65_536


def test_too_many_pending_checkpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("undenia.verify.MAX_PENDING_CHECKPOINTS", 2)
    key = Ed25519PrivateKey.generate()
    sensor = ChainWriter().sensor
    cps = [sign_checkpoint(key, sensor=sensor, seq=i, head=bytes(32)) for i in range(4)]
    assert "limit_reached" in run(cps).codes
    assert MAX_PENDING_CHECKPOINTS == 1024


def test_unsigned_window_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("undenia.verify.MAX_UNSIGNED_WINDOW", 3)
    export = build_export(6)
    key = Ed25519PrivateKey.generate()
    late = sign_checkpoint(key, sensor=export.sensor, seq=0, head=entry_hash(export.records[0]))
    assert run([*export.records, late]).codes == ["limit_reached", "unsigned_events"]


def test_sanitize_for_display() -> None:
    assert sanitize_for_display("a\x1b[31mb", 100) == "a\\u{1b}[31mb"
    assert sanitize_for_display("abcdef", 3) == "abc…"
    assert sanitize_for_display("x\N{RIGHT-TO-LEFT OVERRIDE}y", 100) == "x\\u{202e}y"


def test_load_trusted_keys(export10: Export) -> None:
    good = json.dumps({"sensors": {export10.sensor: [export10.public_key]}}).encode()
    assert load_trusted_keys(good) == {export10.sensor: [export10.public_key]}
    weak = b64url_encode((1).to_bytes(32, "little"))
    for bad in [
        b"[]",
        b"{",
        b'{"sensors": []}',
        b'{"sensors": {}, "x": 1}',
        json.dumps({"sensors": {"nope": []}}).encode(),
        json.dumps({"sensors": {export10.sensor: "k"}}).encode(),
        json.dumps({"sensors": {export10.sensor: [1]}}).encode(),
        json.dumps({"sensors": {export10.sensor: ["abc"]}}).encode(),
        json.dumps({"sensors": {export10.sensor: [weak]}}).encode(),
        b" " * (1024 * 1024 + 1),
    ]:
        with pytest.raises(ValueError, match=r"."):
            load_trusted_keys(bad)


def test_load_trusted_keys_v2(export10: Export) -> None:
    k = export10.public_key
    entry = {"key": k, "from_seq": 3, "until_seq": 7}
    good = json.dumps({"v": 2, "sensors": {export10.sensor: [entry]}}).encode()
    assert load_trusted_keys(good) == {export10.sensor: [KeyValidity(k, 3, 7)]}
    assert KeyValidity(k, 3, 7).contains(3) and KeyValidity(k, 3, 7).contains(7)
    assert not KeyValidity(k, 3, 7).contains(8) and not KeyValidity(k, 3, 7).contains(2)
    s = export10.sensor
    for bad in [
        {"v": 3, "sensors": {}},
        {"v": True, "sensors": {}},
        {"v": 2, "sensors": {s: [k]}},
        {"v": 2, "sensors": {s: [{"key": k}]}},
        {"v": 2, "sensors": {s: [{"key": k, "from_seq": 5, "until_seq": 4}]}},
        {"v": 2, "sensors": {s: [{"key": k, "from_seq": -1, "until_seq": None}]}},
        {"v": 2, "sensors": {s: [{"key": k, "from_seq": None, "until_seq": None}]}},
        {"v": 2, "sensors": {s: [{"key": k, "from_seq": 0, "until_seq": None, "x": 1}]}},
        {"sensors": {s: [{"key": k, "from_seq": 0, "until_seq": None}]}},
    ]:
        with pytest.raises(ValueError, match=r"."):
            load_trusted_keys(json.dumps(bad).encode())


def test_retired_key_is_refused_inside_and_outside_the_export() -> None:
    """Audit PoC: history forged after a hole with a key retired by rotation."""
    old = Ed25519PrivateKey.from_private_bytes(b"A" * 32)
    new = Ed25519PrivateKey.from_private_bytes(b"B" * 32)
    w = ChainWriter()
    s = w.sensor
    ev = [w.append("sensor.started", {"version": "1", "host": "h", "os": "linux"}, agent_id="a")]
    ev += [w.append("process.exec", {"pid": i}, agent_id="a") for i in (1, 2)]
    rotation = sign_key_rotation(old, sensor=s, new_key=new.public_key())
    ev.append(w.append("sensor.key_rotated", rotation, agent_id="a"))
    ev.append(w.append("process.exec", {"pid": 4}, agent_id="a"))
    real = [*ev[:3], sign_checkpoint(old, sensor=s, seq=2, head=entry_hash(ev[2])), *ev[3:5]]
    real.append(sign_checkpoint(new, sensor=s, seq=4, head=entry_hash(ev[4])))
    fw = ChainWriter(s, start_seq=7, prev=b"\x11" * 32)
    forged_events = [fw.append("process.exec", {"pid": 666}, agent_id="a") for _ in range(3)]
    forged = [sign_checkpoint(old, sensor=s, seq=6, head=b"\x11" * 32), *forged_events]
    forged.append(sign_checkpoint(old, sensor=s, seq=9, head=entry_hash(forged_events[-1])))

    def lines(records: list[dict[str, Any]]) -> list[str]:
        return [json.dumps(r, separators=(",", ":")) for r in records]

    # The rotation is in the export: the retired key is refused even with a
    # version 1 keys file, and without keys.
    for keys in (None, {s: [public_key_b64(old)]}):
        report = verify_lines(lines(real + forged), trusted_keys=keys)
        assert report.status is Status.TAMPERED, report.codes
        assert "key_mismatch" in report.codes
    # Only the forged part: a version 1 file cannot tell (legacy, reported);
    # a version 2 file with periods refuses it.
    legacy = verify_lines(lines(forged), trusted_keys={s: [public_key_b64(old)]})
    assert legacy.status is Status.INTACT and legacy.key_source == "pinned_legacy"
    periods = {s: [KeyValidity(public_key_b64(old), 0, 2), KeyValidity(public_key_b64(new), 3)]}
    report = verify_lines(lines(forged), trusted_keys=periods)
    assert report.status is Status.TAMPERED
    assert "retired_key" in report.codes
    assert verify_lines(lines(real), trusted_keys=periods).status is Status.INTACT


def test_streaming_api(export10: Export) -> None:
    verifier = Verifier()
    for n, line in enumerate(export10.lines(), start=1):
        verifier.push_line(n, line.encode())
    assert verifier.finish().status is Status.INTACT


# --- properties -----------------------------------------------------------------


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(n=st.integers(min_value=2, max_value=12), data=st.data())
def test_any_modification_is_tampering(n: int, data: st.DataObject) -> None:
    records = copy.deepcopy(build_export(n, checkpoints_at=[n - 1]).records)
    event = records[data.draw(st.integers(min_value=0, max_value=n - 1))]
    new_pid = data.draw(
        st.integers(min_value=0, max_value=2**31).filter(lambda p: p != event["data"]["pid"])
    )
    event["data"]["pid"] = new_pid
    assert run(records).status is Status.TAMPERED


@settings(max_examples=40)
@given(n=st.integers(min_value=3, max_value=12), data=st.data())
def test_any_deletion_is_tampering(n: int, data: st.DataObject) -> None:
    export = build_export(n, checkpoints_at=[n - 1])
    victim = data.draw(st.integers(min_value=0, max_value=n - 2))
    report = run([r for r in export.records if is_cp(r) or r["seq"] != victim])
    assert report.status is Status.TAMPERED


@settings(max_examples=40)
@given(n=st.integers(min_value=1, max_value=12), data=st.data())
def test_tail_truncation_is_incomplete(n: int, data: st.DataObject) -> None:
    export = build_export(n + 1, checkpoints_at=[n])
    keep = data.draw(st.integers(min_value=0, max_value=n - 1))
    report = run([r for r in export.records if is_cp(r) or r["seq"] <= keep])
    assert report.status is Status.INCOMPLETE
    assert "missing_signed_events" in report.codes


def test_best_effort_helper() -> None:
    assert not is_best_effort({"pid": 1})
    assert not is_best_effort({"completeness": "exhaustive"})
    assert is_best_effort({"completeness": "best_effort"})
    assert is_best_effort({"completeness": "sampled"})
    assert is_best_effort({"completeness": None})
    assert not is_best_effort(None)
