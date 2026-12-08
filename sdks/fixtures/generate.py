# SPDX-License-Identifier: Apache-2.0
"""Generate the cross-SDK fixtures with the Python SDK.

Run from the repository root with the Python SDK installed:

    python sdks/fixtures/generate.py

Signing keys are generated on the fly and discarded: the fixtures only hold
public keys and signatures. Every run produces new identifiers and keys, so
regenerate only when the format or a scenario changes.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import math
import random
import struct
import sys
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from undenia.chain import ChainWriter, entry_hash, entry_hash_b64
from undenia.checkpoint import public_key_b64, sign_checkpoint, sign_key_rotation
from undenia.client import content_sha256, sanitize_data
from undenia.encoding import b64url_encode
from undenia.jcs import canonicalize_str, number_to_string, parse
from undenia.verify import is_empty, verify_lines

HERE = Path(__file__).resolve().parent
Record = dict[str, Any]


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --- JCS --------------------------------------------------------------------------

JCS_VALID = [
    ("rfc8785-arrays", '[56, {"d": true, "10": null, "1": [ ]}]'),
    (
        "rfc8785-french",
        '{"peach": "This sorting order", "péché": "is wrong according to French", '
        '"pêche": "but canonicalization MUST", "sin": "ignore locale"}',
    ),
    (
        "rfc8785-structures",
        '{"1": {"f": {"f": "hi","F": 5} ,"\\n": 56}, "10": { }, "": "empty", "a": { }, '
        '"111": [ {"e": "yes","E": "no" } ], "A": { }}',
    ),
    ("rfc8785-unicode", '{"Unnormalized Unicode":"A\\u030a"}'),
    (
        "rfc8785-weird",
        '{"\\u20ac": "Euro Sign", "\\r": "Carriage Return", "\\u000a": "Newline", '
        '"1": "One", "\\u0080": "Control\\u007f", "\\ud83d\\ude02": "Smiley", '
        '"\\u00f6": "Latin Small Letter O With Diaeresis", '
        '"\\ufb33": "Hebrew Letter Dalet With Dagesh", "</script>": "Browser Challenge"}',
    ),
    ("rfc8785-literals", '{"literals": [null, true, false]}'),
    ("rfc8785-string", '{"string": "\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/"}'),
    (
        "rfc8785-sorting",
        '{"\\u20ac":0,"\\r":0,"\\ufb33":0,"1":0,"\\ud83d\\ude00":0,"\\u0080":0,"\\u00f6":0}',
    ),
    ("integers", "[0, 1, -1, 9007199254740991, -9007199254740991, 1000000]"),
    ("controls", '"\\u0000\\u0001\\b\\t\\n\\u000b\\f\\r\\u001f\\u007f\\u2028\\u2029"'),
    ("astral-keys", '{"\\ud800\\udc00":1,"\\uffff":2,"\\ue000":3,"z":4}'),
    ("empty", '{"a":{},"b":[],"c":""}'),
    ("nested", '{"b":[{"d":[1,{"f":null}],"c":true}],"a":"x"}'),
]

JCS_INVALID = [
    ("float", "1.5"),
    ("integral-float", "1.0"),
    ("exponent", "1e3"),
    ("minus-zero", "-0"),
    ("too-large", "9007199254740992"),
    ("too-small", "-9007199254740992"),
    ("nan", "NaN"),
    ("infinity", "Infinity"),
    ("duplicate-key", '{"a":1,"a":2}'),
    ("duplicate-key-escaped", '{"a":1,"\\u0061":2}'),
    ("lone-high-surrogate", '"\\ud800"'),
    ("lone-low-surrogate", '"\\udc00"'),
    ("trailing-comma", "[1,]"),
    ("single-quotes", "{'a':1}"),
    ("raw-control", '"a\nb"'),
    ("bom", "﻿{}"),
    ("empty", ""),
    ("too-deep", "[" * 65 + "]" * 65),
    ("trailing-garbage", "{} x"),
]

NUMBER_LITERALS = [
    "0.5",
    "100.5",
    "1e21",
    "1e20",
    "1e-7",
    "1e-6",
    "123.456",
    "5e-324",
    "1.7976931348623157e308",
    "333333333.33333329",
    "0.000001234",
    "123456789012345680000",
    "-2.5e-10",
    "4.35",
    "0.1",
    "0.3",
    "2.220446049250313e-16",
]


def jcs_fixture() -> dict[str, Any]:
    rng = random.Random(8785)  # noqa: S311 - reproducible test data, not crypto
    literals = list(NUMBER_LITERALS)
    for _ in range(200):
        bits = rng.getrandbits(64)
        value = struct.unpack("<d", bits.to_bytes(8, "little"))[0]
        if math.isfinite(value):
            literals.append(repr(value))
    valid = []
    for name, text in JCS_VALID:
        canonical = canonicalize_str(parse(text))
        valid.append(
            {
                "name": name,
                "input": text,
                "canonical": canonical,
                "sha256": b64url_encode(hashlib.sha256(canonical.encode()).digest()),
            }
        )
    return {
        "valid": valid,
        "invalid": [{"name": n, "input": t} for n, t in JCS_INVALID],
        "numbers": [{"literal": lit, "string": number_to_string(float(lit))} for lit in literals],
    }


# --- events and exports -------------------------------------------------------------


class Builder:
    def __init__(self, key: Ed25519PrivateKey | None = None) -> None:
        self.key = key or Ed25519PrivateKey.generate()
        self.writer = ChainWriter()
        self.records: list[Record] = []
        self.second = 0

    @property
    def sensor(self) -> str:
        return self.writer.sensor

    def time(self) -> str:
        self.second += 1
        return (
            f"2026-12-08T16:{self.second // 60 % 60:02d}:{self.second % 60:02d}.{self.second:09d}Z"
        )

    def event(self, kind: str, data: Record, agent: str = "claude-code") -> Record:
        event = self.writer.append(kind, data, agent_id=agent, agent_name="", time=self.time())
        self.records.append(event)
        return event

    def checkpoint(self, key: Ed25519PrivateKey | None = None) -> Record:
        cp = sign_checkpoint(
            key or self.key,
            sensor=self.sensor,
            seq=self.writer.next_seq - 1,
            head=self.writer.head,
            time=self.time(),
        )
        self.records.append(cp)
        return cp


def session(builder: Builder, n: int = 12, checkpoint_every: int = 4) -> None:
    samples: list[tuple[str, Record]] = [
        ("sensor.started", {"version": "0.1.0", "host": "dev-laptop", "os": "linux"}),
        (
            "process.exec",
            {
                "pid": 4242,
                "ppid": 1,
                "path": "/usr/bin/git",
                "argv": ["git", "commit", "-m", "fix: élan ✓ 😀"],
                "uid": 1000,
                "cwd": "/home/dev/projet",
            },
        ),
        ("file.write", {"pid": 4242, "path": "/home/dev/projet/src/main.rs"}),
        ("file.rename", {"pid": 4242, "path": "/srv/a", "new_path": "/srv/b"}),
        (
            "net.connect",
            {
                "pid": 4242,
                "proto": "tcp",
                "dst_ip": "203.0.113.7",
                "dst_port": 443,
                "dst_host": "api.example.com",
            },
        ),
        (
            "llm.request",
            {
                "provider": "anthropic",
                "model": "model-x",
                "request_id": "req-1",
                "body_sha256": content_sha256('{"prompt":"hello"}'),
                "tokens_in": 12,
                "tokens_out": 0,
                "temperature": "0.7",
            },
        ),
        (
            "mcp.call",
            {
                "server": "filesystem",
                "tool": "read_file",
                "call_id": "c-1",
                "args_sha256": content_sha256({"path": "/etc/hosts"}),
                "result_sha256": "",
            },
        ),
        (
            "approval.decided",
            {
                "request_id": "a-1",
                "action": "deploy",
                "approver": "alice@example.com",
                "decision": "approved",
            },
        ),
        ("process.exit", {"pid": 4242, "code": -1}),
        (
            "custom.unknown-kind",
            {"nested": {"deep": [1, {"x": None}]}, "\N{LINE SEPARATOR}": "\u0000"},
        ),
        (
            "sensor.health",
            {"cpu_pct_x100": 125, "rss_bytes": 52428800, "buffer_bytes": 0, "send_lag_ms": 3},
        ),
    ]
    for i in range(n):
        kind, data = samples[i % len(samples)]
        builder.event(kind, data)
        if checkpoint_every and (i + 1) % checkpoint_every == 0:
            builder.checkpoint()


def lines_of(records: list[Record]) -> list[str]:
    return [canonicalize_str(r) for r in records]


Scenario = tuple[list[str], dict[str, list[str]] | None]


def scenarios() -> dict[str, Scenario]:
    out: dict[str, Scenario] = {}

    b = Builder()
    session(b)
    base = b.records
    out["ok"] = (lines_of(base), None)
    out["ok-pinned"] = (lines_of(base), {b.sensor: [public_key_b64(b.key)]})
    out["wrong-pinned-key"] = (
        lines_of(base),
        {b.sensor: [public_key_b64(Ed25519PrivateKey.generate())]},
    )
    out["non-canonical-lines"] = (
        [json.dumps(r, ensure_ascii=True, indent=None) for r in base] + [""],
        None,
    )
    out["reversed-events"] = (
        lines_of([r for r in base if "type" not in r][::-1] + [r for r in base if "type" in r]),
        None,
    )

    tail = Builder()
    session(tail, n=10, checkpoint_every=4)
    out["unsigned-tail"] = (lines_of(tail.records), None)
    out["no-checkpoint"] = (lines_of([r for r in tail.records if "type" not in r]), None)

    events = [r for r in base if "type" not in r]
    cps = [r for r in base if "type" in r]

    modified = copy.deepcopy(base)
    next(r for r in modified if r.get("seq") == 2 and "type" not in r)["data"]["pid"] = 1
    out["tampered-data"] = (lines_of(modified), None)

    recomputed = copy.deepcopy(events)
    recomputed[1]["data"]["argv"] = ["git", "status"]
    for i in range(2, len(recomputed)):
        recomputed[i]["prev"] = entry_hash_b64(recomputed[i - 1])
    out["tampered-recomputed-chain"] = (lines_of(recomputed + cps), None)

    out["deleted-middle"] = (lines_of([r for r in base if r.get("seq") != 5 or "type" in r]), None)

    out["gap-bounded-by-checkpoint"] = (
        lines_of([r for r in base if "type" in r or r["seq"] not in (4, 5, 6, 7)]),
        None,
    )
    out["segment-start"] = (lines_of([r for r in base if "type" in r or r["seq"] >= 8]), None)
    out["unanchored-start"] = (lines_of([r for r in base if r["seq"] >= 5]), None)
    out["truncated-after-checkpoint"] = (
        lines_of([r for r in base if "type" in r or r["seq"] <= 9]),
        None,
    )

    bad_sig = copy.deepcopy(base)
    cp = next(r for r in bad_sig if "type" in r)
    sig = bytearray(base64.urlsafe_b64decode(cp["sig"] + "=="))
    sig[10] ^= 1
    cp["sig"] = b64url_encode(bytes(sig))
    out["bad-signature"] = (lines_of(bad_sig), None)

    fork = copy.deepcopy(base)
    dup = copy.deepcopy(events[6])
    dup["data"] = {"pid": 1, "code": 0}
    out["fork-events"] = (lines_of([*fork, dup]), None)
    forged_cp = sign_checkpoint(
        b.key, sensor=b.sensor, seq=11, head=b"\x07" * 32, time="2026-12-08T17:00:00.000000000Z"
    )
    out["fork-checkpoints"] = (lines_of([*base, forged_cp]), None)
    early = sign_checkpoint(
        b.key,
        sensor=b.sensor,
        seq=1,
        head=entry_hash(events[1]),
        time="2026-12-08T17:00:00.000000000Z",
    )
    out["checkpoint-regression"] = (lines_of([*base, early]), None)

    reordered = copy.deepcopy(base)
    evs = [r for r in reordered if "type" not in r]
    evs[1]["seq"], evs[2]["seq"] = 2, 1
    out["reordered"] = (lines_of(reordered), None)

    genesis = copy.deepcopy(base)
    genesis[0]["prev"] = "B" + "A" * 42
    out["bad-genesis"] = (lines_of(genesis), None)

    invalid = copy.deepcopy(base)
    invalid[3]["extra"] = True
    out["invalid-event"] = (lines_of(invalid), None)

    out["invalid-json"] = ([*lines_of(base[:3]), '{"v":1,'], None)
    out["float-in-data"] = (
        [*lines_of(base[:3]), lines_of(base[3:4])[0].replace('"pid":4242', '"pid":4242.0')],
        None,
    )
    out["empty"] = ([], None)

    gap = Builder()
    for i in range(3):
        gap.event("process.exit", {"pid": i, "code": 0})
    gap.checkpoint()
    gap.event("sensor.gap", {"from_seq": 3, "to_seq": 3, "reason": "buffer overflow"})
    gap.checkpoint()
    out["declared-gap"] = (lines_of(gap.records), None)

    gap2 = Builder()
    for i in range(4):
        gap2.event("process.exit", {"pid": i, "code": 0})
    gap2.checkpoint()
    for i in range(3):
        gap2.event("process.exit", {"pid": 10 + i, "code": 0})
    gap2.event("sensor.gap", {"from_seq": 4, "to_seq": 6, "reason": "sensor crash"})
    gap2.checkpoint()
    out["declared-gap-missing-events"] = (
        lines_of([r for r in gap2.records if "type" in r or r["seq"] not in (4, 5, 6)]),
        None,
    )
    bad_gap = Builder()
    bad_gap.event("sensor.gap", {"from_seq": 3, "to_seq": 9, "reason": "after itself"})
    bad_gap.checkpoint()
    out["invalid-gap-event"] = (lines_of(bad_gap.records), None)

    old, new = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    rot = Builder(old)
    rot.event("sensor.started", {"version": "0.1.0", "host": "h", "os": "darwin"})
    rot.checkpoint()
    rot.event(
        "sensor.key_rotated", sign_key_rotation(old, sensor=rot.sensor, new_key=new.public_key())
    )
    rot.event("process.exit", {"pid": 1, "code": 0})
    rot.checkpoint(new)
    out["key-rotation"] = (lines_of(rot.records), {rot.sensor: [public_key_b64(old)]})

    attacker = Ed25519PrivateKey.generate()
    forged = Builder(attacker)
    forged.event(
        "sensor.key_rotated",
        {
            "old_key": public_key_b64(old),
            "new_key": public_key_b64(attacker),
            "sig_by_old": b64url_encode(bytes(64)),
        },
    )
    forged.checkpoint()
    out["forged-key-rotation"] = (lines_of(forged.records), {forged.sensor: [public_key_b64(old)]})

    weak = Builder()
    weak.event("process.exit", {"pid": 1, "code": 0})
    identity = (1).to_bytes(32, "little")
    weak_cp = {
        "v": 1,
        "type": "checkpoint",
        "sensor": weak.sensor,
        "seq": 0,
        "head": b64url_encode(weak.writer.head),
        "time": "2026-12-08T16:30:00.000000000Z",
        "key": b64url_encode(identity),
        "sig": b64url_encode(identity + bytes(32)),
    }
    out["small-order-key"] = (lines_of([*weak.records, weak_cp]), None)

    other = Builder()
    session(other, n=6, checkpoint_every=3)
    out["two-sensors"] = (lines_of(base + other.records), None)
    return out


def summary(lines: list[str], keys: dict[str, list[str]] | None) -> dict[str, Any]:
    report = verify_lines(lines, trusted_keys=keys)
    first = report.first_tampered()
    fields = (
        "sensor",
        "first_seq",
        "last_seq",
        "events",
        "checkpoints",
        "last_signed_seq",
        "keys",
        "segments",
        "gaps",
        "declared_gaps",
        "unsigned",
    )
    return {
        "status": report.to_dict()["status"],
        "exit_code": report.exit_code,
        "cli_exit_code": 3 if is_empty(report) else report.exit_code,
        "codes": report.codes,
        "first_tampered_line": first.line if first else None,
        "counts": [
            report.lines,
            report.events,
            report.checkpoints,
            report.tampered_findings,
            report.incomplete_findings,
        ],
        "sensors": [{k: s.to_dict()[k] for k in fields} for s in report.sensors],
    }


def entries_fixture() -> list[dict[str, str]]:
    b = Builder()
    session(b, n=11, checkpoint_every=0)
    return [{"event": canonicalize_str(e), "entry_hash": entry_hash_b64(e)} for e in b.records]


# --- declared events -------------------------------------------------------------------

DECLARED_INPUTS: list[Record] = [
    {"prompt": "Résume ce contrat", "model": "m", "temperature": 0.7, "top_p": 0.95},
    {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 1024},
    {"nested": {"Body": "secret", "args": {"path": "/etc/passwd"}, "ok": True}, "n": None},
    {"ratios": [0.1, 0.2, 1e-7, 1e21, -2.5], "big": 1.5e300},
    {"result": ["a", 1, None], "headers": {"Authorization": "Bearer x"}, "path": "/srv"},
    {"text": "😀" * 3, "output": "", "input": 0},
    {"long": "é" * 40000},
]


def declared_fixture() -> dict[str, Any]:
    content_values: list[Any] = [
        "",
        "hello",
        "é😀",
        {"b": 1, "a": [0.5, "x"]},
        [1, 2.25, None],
        {"z": {"y": True}},
    ]
    return {
        "sanitize": [{"input": d, "output": sanitize_data(d)} for d in DECLARED_INPUTS],
        "content_sha256": [{"value": v, "sha256": content_sha256(v)} for v in content_values],
    }


def main() -> int:
    write_json(HERE / "jcs.json", jcs_fixture())
    write_json(HERE / "entries.json", entries_fixture())
    write_json(HERE / "declared.json", declared_fixture())
    exports = HERE / "exports"
    exports.mkdir(exist_ok=True)
    for old in exports.glob("*.jsonl"):
        old.unlink()
    expected: dict[str, Any] = {}
    for name, (lines, keys) in scenarios().items():
        (exports / f"{name}.jsonl").write_text(
            "".join(line + "\n" for line in lines), encoding="utf-8"
        )
        entry = summary(lines, keys)
        if keys:
            entry["trusted_keys"] = keys
        expected[f"{name}.jsonl"] = entry
    write_json(exports / "expected.json", expected)
    print(f"wrote {len(expected)} export scenarios to {exports}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
