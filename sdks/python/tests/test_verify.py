# SPDX-License-Identifier: Apache-2.0
"""Export verification: ok, incomplete, tampered and input errors."""

from __future__ import annotations

import copy
import io
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from undenia.chain import ChainWriter, entry_hash, entry_hash_b64
from undenia.checkpoint import public_key_b64, sign_checkpoint, sign_key_rotation
from undenia.encoding import b64url_encode
from undenia.jcs import canonicalize_str
from undenia.verify import (
    Report,
    Severity,
    Status,
    describe,
    parse_key_spec,
    verify_file,
    verify_lines,
    verify_stream,
)

from conftest import Export, build_export


def codes(report: Report) -> set[str]:
    return {f.code for f in report.all_findings()}


def run(records: list[dict[str, Any]], **kwargs: Any) -> Report:
    return verify_lines([canonicalize_str(r) for r in records], **kwargs)


def test_valid_export_is_ok(export10: Export) -> None:
    report = verify_lines(export10.lines())
    assert report.status is Status.OK, describe(report)
    (sensor,) = report.sensors
    assert sensor.first_seq == 0 and sensor.last_seq == 9 and sensor.events == 10
    assert sensor.last_signed_seq == 9 and sensor.checkpoints == 2
    assert sensor.unsigned_tail is None and sensor.gaps == []
    assert sensor.keys == [export10.public_key] and not sensor.keys_pinned
    assert codes(report) == {"key_not_pinned"}
    data = report.to_dict()
    assert data["status"] == "ok" and data["exit_code"] == 0


def test_pinned_key(export10: Export) -> None:
    report = verify_lines(export10.lines(), trusted_keys={export10.sensor: [export10.public_key]})
    assert report.status is Status.OK and codes(report) == set()
    assert report.sensors[0].keys_pinned
    other = public_key_b64(Ed25519PrivateKey.generate())
    report = verify_lines(export10.lines(), trusted_keys={export10.sensor: [other]})
    assert report.status is Status.INCOMPLETE
    assert {"untrusted_key", "unsigned_tail"} <= codes(report)


def test_non_canonical_line_formatting_is_accepted(export10: Export) -> None:
    import json

    lines = [json.dumps(r, indent=None, separators=(", ", ": ")) for r in export10.records]
    assert verify_lines(lines).status is Status.OK
    assert verify_lines([*export10.lines(), "", "   "]).status is Status.OK


def test_lines_in_any_order(export10: Export) -> None:
    lines = export10.lines()
    events = [line for line in lines if '"type"' not in line]
    cps = [line for line in lines if '"type"' in line]
    assert verify_lines(list(reversed(events)) + cps).status is Status.OK


def test_unsigned_tail_is_incomplete() -> None:
    export = build_export(10, checkpoints_at=[5])
    report = verify_lines(export.lines())
    assert report.status is Status.INCOMPLETE
    assert report.sensors[0].unsigned_tail == (6, 9)
    assert report.sensors[0].last_signed_seq == 5
    assert "unsigned_tail" in codes(report)


def test_no_checkpoint_is_incomplete() -> None:
    report = verify_lines(build_export(3).lines())
    assert report.status is Status.INCOMPLETE
    assert report.sensors[0].unsigned_tail == (0, 2)


@pytest.mark.parametrize("field", ["data", "kind", "time", "agent", "id"])
def test_modified_event_is_tampered(export10: Export, field: str) -> None:
    records = copy.deepcopy(export10.records)
    target = records[2]  # seq 2, before checkpoint at 4
    values: dict[str, Any] = {
        "data": {"pid": 1, "code": 1},
        "kind": "process.exec",
        "time": "2026-12-08T16:21:59.000000000Z",
        "agent": {"id": "other", "name": ""},
        "id": "01938a8e-6b5c-7c3a-9f1e-2d4b6a8c0e1f",
    }
    target[field] = values[field]
    report = run(records)
    assert report.status is Status.TAMPERED
    assert "chain_break" in codes(report)


def test_recomputed_chain_breaks_signature(export10: Export) -> None:
    # Attacker rewrites event 2 and recomputes every following prev.
    events = copy.deepcopy(export10.events())
    events[2]["data"] = {"pid": 666, "code": 0}
    for i in range(3, len(events)):
        events[i]["prev"] = entry_hash_b64(events[i - 1])
    cps = [r for r in export10.records if "type" in r]
    report = run(events + cps)
    assert report.status is Status.TAMPERED
    assert "head_mismatch" in codes(report)


def test_deleted_event_in_the_middle_is_tampered(export10: Export) -> None:
    records = [r for r in export10.records if r.get("seq") != 6 or "type" in r]
    report = run(records)
    assert report.status is Status.TAMPERED
    assert "undeclared_gap" in codes(report)
    assert report.sensors[0].gaps == [(6, 6)]


def test_reordered_events_are_tampered(export10: Export) -> None:
    records = copy.deepcopy(export10.records)
    events = [r for r in records if "type" not in r]
    events[1]["seq"], events[2]["seq"] = 2, 1
    assert run(records).status is Status.TAMPERED


def test_inserted_event_is_tampered(export10: Export) -> None:
    records = copy.deepcopy(export10.records)
    fake = copy.deepcopy(records[0])
    fake["seq"] = 10
    fake["prev"] = "A" * 43
    records.append(fake)
    report = run(records)
    assert report.status is Status.TAMPERED
    assert "chain_break" in codes(report)


def test_conflicting_duplicate_is_fork(export10: Export) -> None:
    records = copy.deepcopy(export10.records)
    dup = copy.deepcopy(records[3])
    dup["data"] = {"pid": 9, "code": 9}
    records.append(dup)
    report = run(records)
    assert report.status is Status.TAMPERED
    assert "fork" in codes(report)


def test_identical_duplicate_is_info(export10: Export) -> None:
    records = [*export10.records, export10.records[3]]
    report = run(records)
    assert report.status is Status.OK
    assert "duplicate_event" in codes(report)


def test_bad_signature_is_tampered(export10: Export) -> None:
    records = copy.deepcopy(export10.records)
    cp = next(r for r in records if "type" in r)
    sig = bytearray(64)
    cp["sig"] = b64url_encode(bytes(sig))
    assert "bad_signature" in codes(run(records))
    assert run(records).status is Status.TAMPERED


def test_checkpoint_fork_and_regression() -> None:
    key = Ed25519PrivateKey.generate()
    export = build_export(6, checkpoints_at=[2, 5], key=key)
    forged = sign_checkpoint(key, sensor=export.sensor, seq=5, head=b"\x07" * 32)
    report = run([*export.records, forged])
    assert report.status is Status.TAMPERED
    assert {"fork", "head_mismatch"} <= codes(report)
    early = sign_checkpoint(key, sensor=export.sensor, seq=1, head=entry_hash(export.events()[1]))
    report = run([*export.records, early])
    assert "checkpoint_regression" in codes(report)


def test_segment_start_with_checkpoint_is_ok() -> None:
    export = build_export(10, checkpoints_at=[4, 9])
    records = [r for r in export.records if "type" in r or r["seq"] >= 5]
    report = run(records)
    assert report.status is Status.OK, describe(report)
    assert report.sensors[0].first_seq == 5


def test_segment_start_with_wrong_anchor_is_tampered() -> None:
    export = build_export(10, checkpoints_at=[4, 9])
    records = copy.deepcopy([r for r in export.records if "type" in r or r["seq"] >= 5])
    first = next(r for r in records if r.get("seq") == 5 and "type" not in r)
    first["prev"] = "B" + "A" * 42
    assert run(records).status is Status.TAMPERED


def test_segment_start_without_checkpoint_is_incomplete() -> None:
    export = build_export(10, checkpoints_at=[9])
    records = [r for r in export.records if r["seq"] >= 5]
    report = run(records)
    assert report.status is Status.INCOMPLETE
    assert "unanchored_start" in codes(report)


def test_gap_bounded_by_checkpoint_is_incomplete() -> None:
    export = build_export(10, checkpoints_at=[2, 6, 9])
    records = [r for r in export.records if "type" in r or r["seq"] not in (4, 5, 6)]
    report = run(records)
    assert report.status is Status.INCOMPLETE, describe(report)
    assert report.sensors[0].gaps == [(4, 6)]
    assert "gap" in codes(report)


def test_declared_gap_is_incomplete() -> None:
    export = build_export(
        6,
        checkpoints_at=[5],
        kinds={3: ("sensor.gap", {"from_seq": 1, "to_seq": 2, "reason": "buffer overflow"})},
    )
    report = verify_lines(export.lines())
    assert report.status is Status.INCOMPLETE
    assert report.sensors[0].declared_gaps == [
        {"seq": 3, "from_seq": 1, "to_seq": 2, "reason": "buffer overflow"}
    ]


def test_declared_gap_covers_missing_events() -> None:
    export = build_export(
        8,
        checkpoints_at=[2, 7],
        kinds={6: ("sensor.gap", {"from_seq": 4, "to_seq": 5, "reason": "crash"})},
    )
    records = [r for r in export.records if "type" in r or r["seq"] not in (4, 5)]
    report = run(records)
    assert report.status is Status.INCOMPLETE, describe(report)
    assert "undeclared_gap" not in codes(report)


def test_truncated_after_checkpoint_is_incomplete() -> None:
    export = build_export(10, checkpoints_at=[4, 9])
    records = [r for r in export.records if "type" in r or r["seq"] <= 7]
    report = run(records)
    assert report.status is Status.INCOMPLETE
    assert {"missing_signed_events", "unsigned_tail"} <= codes(report)


def test_bad_genesis() -> None:
    export = build_export(3, checkpoints_at=[2])
    records = copy.deepcopy(export.records)
    records[0]["prev"] = "B" + "A" * 42
    report = run(records)
    assert report.status is Status.TAMPERED and "bad_genesis" in codes(report)


def test_invalid_event_and_record() -> None:
    export = build_export(3, checkpoints_at=[2])
    records = copy.deepcopy(export.records)
    records[1]["extra"] = 1
    report = run(records)
    assert report.status is Status.TAMPERED and "invalid_event" in codes(report)
    report = run([*export.records, {"sensor": "nope"}])
    assert "invalid_record" in codes(report)
    cp = copy.deepcopy(export.records[-1])
    cp["type"] = "other"
    assert "invalid_checkpoint" in codes(run([*export.records, cp]))


def test_input_errors() -> None:
    export = build_export(2, checkpoints_at=[1])
    assert verify_lines([]).status is Status.ERROR
    assert verify_lines(["", ""]).status is Status.ERROR
    report = verify_lines([*export.lines(), "{not json"])
    assert report.status is Status.ERROR and "invalid_json" in codes(report)
    assert "invalid_json" in codes(verify_lines(["[1,2]"]))
    assert "invalid_json" in codes(verify_lines([b'{"a":"\xff"}']))
    assert "invalid_json" in codes(verify_lines(['{"seq":1.0}']))
    assert "line_too_long" in codes(verify_lines(["x" * 2000], max_line_bytes=1024))
    assert "line_too_long" in codes(verify_lines([None]))


def test_stream_and_file(tmp_path: Path, export10: Export) -> None:
    payload = ("\n".join(export10.lines()) + "\n").encode()
    assert verify_stream(io.BytesIO(payload)).status is Status.OK
    path = tmp_path / "export.jsonl"
    path.write_bytes(payload)
    assert verify_file(path).status is Status.OK
    assert verify_file(tmp_path / "missing.jsonl").status is Status.ERROR
    long_line = b"x" * 5000 + b"\n"
    report = verify_stream(io.BytesIO(long_line + payload), max_line_bytes=4096)
    assert report.status is Status.ERROR and "line_too_long" in codes(report)
    # The oversized line is skipped without desynchronising the following lines.
    assert report.sensors[0].events == 10


def test_key_rotation() -> None:
    old = Ed25519PrivateKey.generate()
    new = Ed25519PrivateKey.generate()
    writer = ChainWriter()
    records: list[dict[str, Any]] = []
    for i in range(6):
        if i == 2:
            data = sign_key_rotation(old, sensor=writer.sensor, new_key=new.public_key())
            event = writer.append("sensor.key_rotated", data, agent_id="sensor")
        else:
            event = writer.append("process.exit", {"pid": i, "code": 0}, agent_id="a")
        records.append(event)
        if i == 1:
            records.append(sign_checkpoint(old, sensor=writer.sensor, seq=1, head=writer.head))
        if i == 5:
            records.append(sign_checkpoint(new, sensor=writer.sensor, seq=5, head=writer.head))
    pinned = {writer.sensor: [public_key_b64(old)]}
    report = run(records, trusted_keys=pinned)
    assert report.status is Status.OK, describe(report)
    assert report.sensors[0].keys == sorted([public_key_b64(old), public_key_b64(new)])
    # Without pinning, the first key is trusted and the rotation extends trust.
    assert run(records).status is Status.OK
    # A rotation from an untrusted key does not extend trust.
    other = {writer.sensor: [public_key_b64(Ed25519PrivateKey.generate())]}
    report = run(records, trusted_keys=other)
    assert report.status is Status.INCOMPLETE and "untrusted_key" in codes(report)


def test_forged_key_rotation_is_tampered() -> None:
    old = Ed25519PrivateKey.generate()
    attacker = Ed25519PrivateKey.generate()
    export = build_export(
        4,
        checkpoints_at=[3],
        key=attacker,
        kinds={
            1: (
                "sensor.key_rotated",
                {
                    "old_key": public_key_b64(old),
                    "new_key": public_key_b64(attacker),
                    "sig_by_old": b64url_encode(bytes(64)),
                },
            )
        },
    )
    report = verify_lines(export.lines(), trusted_keys={export.sensor: [public_key_b64(old)]})
    assert report.status is Status.TAMPERED
    assert {"bad_rotation_signature", "untrusted_key"} <= codes(report)


def test_invalid_gap_event_is_tampered() -> None:
    export = build_export(
        4,
        checkpoints_at=[3],
        kinds={1: ("sensor.gap", {"from_seq": 5, "to_seq": 6, "reason": "after itself"})},
    )
    report = verify_lines(export.lines())
    assert report.status is Status.TAMPERED and "invalid_gap_event" in codes(report)


def test_multiple_sensors_and_absent_pinned() -> None:
    a = build_export(3, checkpoints_at=[2])
    b = build_export(4, checkpoints_at=[1])
    report = verify_lines(
        a.lines() + b.lines(), trusted_keys={a.sensor: [a.public_key], ChainWriter().sensor: ["x"]}
    )
    assert len(report.sensors) == 2
    assert report.status is Status.INCOMPLETE
    assert "sensor_absent" in codes(report)
    statuses = {s.sensor: s.status for s in report.sensors}
    assert statuses[a.sensor] is Status.OK and statuses[b.sensor] is Status.INCOMPLETE


def test_checkpoints_without_events() -> None:
    export = build_export(3, checkpoints_at=[2])
    report = run([export.records[-1]])
    assert report.status is Status.INCOMPLETE and "no_events" in codes(report)


def test_describe_and_key_spec(export10: Export) -> None:
    text = describe(verify_lines([*build_export(3, checkpoints_at=[0]).lines(), "{"]))
    assert "unsigned tail" in text and "invalid_json" in text
    sensor, key = parse_key_spec(f"{export10.sensor}={export10.public_key}")
    assert (sensor, key) == (export10.sensor, export10.public_key)
    for bad in ["x", f"{export10.sensor}=abc", f"nope={export10.public_key}"]:
        with pytest.raises(ValueError, match=r"expected|public key"):
            parse_key_spec(bad)


def test_severity_values() -> None:
    assert [s.value for s in Severity] == ["info", "incomplete", "tampered", "error"]
    assert [int(s) for s in Status] == [0, 1, 2, 3]


# --- properties -----------------------------------------------------------------


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    n=st.integers(min_value=2, max_value=12),
    data=st.data(),
)
def test_any_single_modification_is_detected(n: int, data: st.DataObject) -> None:
    export = build_export(n, checkpoints_at=[n - 1])
    records = copy.deepcopy(export.records)
    index = data.draw(st.integers(min_value=0, max_value=n - 1))
    event = records[index]
    new_pid = data.draw(
        st.integers(min_value=0, max_value=2**31).filter(lambda p: p != event["data"]["pid"])
    )
    event["data"]["pid"] = new_pid
    assert run(records).status is Status.TAMPERED


@settings(max_examples=40)
@given(n=st.integers(min_value=3, max_value=12), data=st.data())
def test_any_middle_deletion_is_detected(n: int, data: st.DataObject) -> None:
    export = build_export(n, checkpoints_at=[n - 1])
    victim = data.draw(st.integers(min_value=1, max_value=n - 2))
    records = [r for r in export.records if "type" in r or r["seq"] != victim]
    assert run(records).status is Status.TAMPERED


@settings(max_examples=40)
@given(n=st.integers(min_value=1, max_value=12), data=st.data())
def test_tail_truncation_is_never_ok(n: int, data: st.DataObject) -> None:
    export = build_export(n + 1, checkpoints_at=[n])
    keep = data.draw(st.integers(min_value=0, max_value=n - 1))
    records = [r for r in export.records if "type" in r or r["seq"] <= keep]
    assert run(records).status is Status.INCOMPLETE
