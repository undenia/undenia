# SPDX-License-Identifier: Apache-2.0
"""Encoding helpers, events, entry hashes, chains and checkpoints."""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from hypothesis import given
from hypothesis import strategies as st

from conftest import build_export
from undenia.chain import (
    MAX_STRING_BYTES,
    ZERO_HASH,
    ChainWriter,
    EventError,
    entry_hash,
    entry_hash_b64,
    format_time,
    validate_event,
    validate_time,
)
from undenia.checkpoint import (
    CheckpointError,
    checkpoint_message,
    public_key_b64,
    sign_checkpoint,
    validate_checkpoint,
    verify_checkpoint_signature,
)
from undenia.encoding import (
    EncodingError,
    b64url_decode,
    b64url_encode,
    is_uuid_v7,
    sha256_b64url,
    uuid7,
)

SPEC_EVENT: dict[str, Any] = {
    "v": 1,
    "id": "01938a8e-6b5c-7c3a-9f1e-2d4b6a8c0e1f",
    "sensor": "01938a8e-0000-7000-8000-000000000001",
    "seq": 0,
    "time": "2026-12-08T16:21:00.000000000Z",
    "kind": "process.exec",
    "agent": {"id": "claude-code", "name": ""},
    "data": {
        "pid": 4242,
        "ppid": 1,
        "path": "/usr/bin/git",
        "argv": ["git", "status"],
        "uid": 1000,
        "cwd": "/home/dev",
    },
    "prev": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
}


# --- encoding -----------------------------------------------------------------


def test_b64url_roundtrip_and_canonical() -> None:
    assert b64url_encode(bytes(32)) == "A" * 43
    assert b64url_decode("A" * 43, length=32) == bytes(32)
    assert b64url_encode(b"\xfb\xff") == "-_8"
    for bad in ["A" * 43 + "=", "AAA+", "AAA/", "A", "AB", "AAAAA", "Ä", 5]:
        with pytest.raises(EncodingError):
            b64url_decode(bad)  # type: ignore[arg-type]
    # "AB" has non-zero trailing bits -> non canonical; "AA" is canonical
    assert b64url_decode("AA") == b"\x00"
    with pytest.raises(EncodingError):
        b64url_decode("AA", length=2)


@given(st.binary(max_size=100))
def test_b64url_property(data: bytes) -> None:
    text = b64url_encode(data)
    assert "=" not in text
    assert b64url_decode(text) == data


def test_uuid7() -> None:
    ids = [uuid7() for _ in range(5000)]
    assert all(is_uuid_v7(i) for i in ids)
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)
    assert not is_uuid_v7("01938A8E-6B5C-7C3A-9F1E-2D4B6A8C0E1F")
    assert not is_uuid_v7("01938a8e-6b5c-4c3a-9f1e-2d4b6a8c0e1f")  # v4
    assert not is_uuid_v7("01938a8e-6b5c-7c3a-cf1e-2d4b6a8c0e1f")  # bad variant
    assert not is_uuid_v7(None)


def test_sha256_b64url() -> None:
    assert sha256_b64url("abc") == b64url_encode(hashlib.sha256(b"abc").digest())


# --- time ---------------------------------------------------------------------


def test_time_format() -> None:
    assert validate_time("2026-12-08T16:21:00.000000000Z")
    assert validate_time("2016-12-31T23:59:60.123456789Z")
    for bad in [
        "2026-12-08T16:21:00Z",
        "2026-12-08T16:21:00.000000000+00:00",
        "2026-12-08t16:21:00.000000000z",
        "2026-02-30T00:00:00.000000000Z",
        "2026-12-08T24:00:00.000000000Z",
        "2026-12-08T16:21:00.0000000000Z",
        1,
    ]:
        assert not validate_time(bad)
    when = dt.datetime(2026, 12, 8, 16, 21, 0, 123456, tzinfo=dt.timezone.utc)
    assert format_time(when) == "2026-12-08T16:21:00.123456000Z"
    assert format_time(when, nanos=7) == "2026-12-08T16:21:00.000000007Z"
    assert validate_time(format_time())
    with pytest.raises(ValueError, match="aware"):
        format_time(dt.datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="nanos"):
        format_time(when, nanos=10**9)


# --- events -------------------------------------------------------------------


def test_spec_event_is_valid_and_hash_is_prefixed_jcs() -> None:
    assert validate_event(SPEC_EVENT) == []
    jcs = (
        b'{"agent":{"id":"claude-code","name":""},"data":{"argv":["git","status"],'
        b'"cwd":"/home/dev","path":"/usr/bin/git","pid":4242,"ppid":1,"uid":1000},'
        b'"id":"01938a8e-6b5c-7c3a-9f1e-2d4b6a8c0e1f","kind":"process.exec",'
        b'"prev":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",'
        b'"sensor":"01938a8e-0000-7000-8000-000000000001","seq":0,'
        b'"time":"2026-12-08T16:21:00.000000000Z","v":1}'
    )
    expected = hashlib.sha256(b"undenia/v1/entry\x00" + jcs).digest()
    assert entry_hash(SPEC_EVENT) == expected
    assert entry_hash_b64(SPEC_EVENT) == b64url_encode(expected)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda e: e.pop("prev"), "missing"),
        (lambda e: e.update(extra=1), "unexpected"),
        (lambda e: e.update(v=2), "v must"),
        (lambda e: e.update(v=True), "v must"),
        (lambda e: e.update(id="not-a-uuid"), "id must"),
        (lambda e: e.update(seq=-1), "seq must"),
        (lambda e: e.update(seq=True), "seq must"),
        (lambda e: e.update(seq=2**53), "seq must"),
        (lambda e: e.update(time="yesterday"), "time must"),
        (lambda e: e.update(kind=""), "kind must"),
        (lambda e: e.update(agent=[]), "agent must"),
        (lambda e: e.update(agent={"id": "a"}), "exactly"),
        (lambda e: e.update(agent={"id": "", "name": ""}), "agent.id"),
        (lambda e: e.update(agent={"id": "a", "name": 1}), "agent.name"),
        (lambda e: e.update(data=[]), "data must"),
        (lambda e: e.update(prev="AAAA"), "prev must"),
        (lambda e: e.update(data={"x": 1.5}), "canonicalizable"),
        (lambda e: e.update(data={"x": 2**60}), "canonicalizable"),
    ],
)
def test_event_validation(mutation: Any, message: str) -> None:
    event = {**SPEC_EVENT, "agent": dict(SPEC_EVENT["agent"]), "data": dict(SPEC_EVENT["data"])}
    mutation(event)
    problems = validate_event(event)
    assert any(message in p for p in problems), problems


def test_validate_event_non_object() -> None:
    assert validate_event([]) == ["event is not an object"]


def test_chain_writer_links() -> None:
    writer = ChainWriter()
    assert writer.head == ZERO_HASH
    first = writer.append(
        "sensor.started", {"version": "0.1.0", "host": "h", "os": "linux"}, agent_id="sensor"
    )
    second = writer.append("process.exit", {"pid": 1, "code": 0}, agent_id="a")
    assert first["seq"] == 0 and second["seq"] == 1
    assert first["prev"] == "A" * 43
    assert second["prev"] == entry_hash_b64(first)
    assert writer.head == entry_hash(second)
    assert writer.next_seq == 2
    assert validate_event(first) == [] and validate_event(second) == []


def test_chain_writer_resume_and_errors() -> None:
    writer = ChainWriter(start_seq=10, prev=b"\x01" * 32)
    event = writer.append("x.y", {}, agent_id="a")
    assert event["seq"] == 10 and event["prev"] == b64url_encode(b"\x01" * 32)
    with pytest.raises(EventError):
        ChainWriter("nope")
    with pytest.raises(EventError):
        ChainWriter(start_seq=-1)
    with pytest.raises(EventError):
        ChainWriter(start_seq=0, prev=b"\x01" * 32)
    with pytest.raises(EventError):
        ChainWriter(start_seq=3)
    with pytest.raises(EventError):
        writer.append("", {}, agent_id="a")
    with pytest.raises(EventError):
        writer.append("x", {"f": 0.5}, agent_id="a")
    # a failed append does not advance the chain
    assert writer.next_seq == 11
    exhausted = ChainWriter(start_seq=2**53 - 1, prev=bytes(32))
    exhausted.append("x", {}, agent_id="a")
    with pytest.raises(EventError):
        exhausted.append("x", {}, agent_id="a")


def test_chain_writer_truncates_long_strings() -> None:
    writer = ChainWriter()
    event = writer.append(
        "file.write",
        {"pid": 1, "path": "é" * MAX_STRING_BYTES, "nested": ["x" * (MAX_STRING_BYTES + 1)]},
        agent_id="a",
    )
    assert event["data"]["truncated"] is True
    assert len(event["data"]["path"].encode()) <= MAX_STRING_BYTES
    assert len(event["data"]["nested"][0]) == MAX_STRING_BYTES


# --- checkpoints ----------------------------------------------------------------


def test_checkpoint_sign_and_verify() -> None:
    export = build_export(3, checkpoints_at=[2])
    checkpoint = export.records[-1]
    assert validate_checkpoint(checkpoint) == []
    assert verify_checkpoint_signature(checkpoint)
    assert checkpoint["key"] == export.public_key
    assert checkpoint_message(checkpoint).startswith(b"undenia/v1/checkpoint\x00{")
    assert b'"sig"' not in checkpoint_message(checkpoint)
    for member, value in [
        ("seq", 1),
        ("head", "A" * 43),
        ("time", "2026-12-08T16:22:01.000000000Z"),
        ("sensor", uuid7()),
        ("key", public_key_b64(Ed25519PrivateKey.generate())),
    ]:
        assert not verify_checkpoint_signature({**checkpoint, member: value})
    assert not verify_checkpoint_signature({**checkpoint, "sig": "A" * 86})
    assert not verify_checkpoint_signature({**checkpoint, "sig": "bad"})


def test_checkpoint_validation_and_errors() -> None:
    key = Ed25519PrivateKey.generate()
    with pytest.raises(CheckpointError):
        sign_checkpoint(key, sensor=uuid7(), seq=0, head=b"short")
    with pytest.raises(CheckpointError):
        sign_checkpoint(key, sensor="nope", seq=0, head=bytes(32))
    with pytest.raises(CheckpointError):
        sign_checkpoint(key, sensor=uuid7(), seq=-1, head=bytes(32))
    cp = sign_checkpoint(key, sensor=uuid7(), seq=0, head=bytes(32))
    assert validate_checkpoint("x") == ["checkpoint is not an object"]
    assert any("type" in p for p in validate_checkpoint({**cp, "type": "event"}))
    assert any("unexpected" in p for p in validate_checkpoint({**cp, "extra": 1}))
    assert any(
        "missing" in p for p in validate_checkpoint({k: v for k, v in cp.items() if k != "head"})
    )
    assert any("v must" in p for p in validate_checkpoint({**cp, "v": True}))
    assert any("sig must" in p for p in validate_checkpoint({**cp, "sig": "AAAA"}))
    assert any("time must" in p for p in validate_checkpoint({**cp, "time": "now"}))
    assert any("sensor" in p for p in validate_checkpoint({**cp, "sensor": "x"}))
    assert any("seq" in p for p in validate_checkpoint({**cp, "seq": "1"}))
