// SPDX-License-Identifier: Apache-2.0

//! Deterministic generator of the test vectors in `spec/vectors/`.
//!
//! All keys derive from [`SEED`], a public, NON-SECRET string. Never use these
//! keys for anything but tests.

#![allow(dead_code, clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use undenia_format::ed25519_dalek::SigningKey;
use undenia_format::{
    Agent, ChainWriter, Checkpoint, Event, EventDraft, Hash256, KeyRotation, KeyValidity, Kind,
    PublicKey, Receipt, Timestamp, TrustedKeys, Uuid7,
};

/// Public, non-secret seed of every key and identifier in the vectors.
pub const SEED: &str = "undenia/v1/test-vectors/NOT-SECRET-DO-NOT-USE";

/// 2026-12-08T16:21:00Z in nanoseconds.
pub const BASE_NS: u64 = 1_796_746_860_000_000_000;

pub fn derive(label: &str) -> [u8; 32] {
    let mut h = Sha256::new();
    h.update(SEED.as_bytes());
    h.update([0u8]);
    h.update(label.as_bytes());
    h.finalize().into()
}

pub fn key(name: &str) -> SigningKey {
    SigningKey::from_bytes(&derive(&format!("key/{name}")))
}

pub fn pk(name: &str) -> PublicKey {
    PublicKey::from(&key(name).verifying_key())
}

pub fn uuid(label: &str, ms: u64) -> Uuid7 {
    let d = derive(&format!("uuid/{label}"));
    let mut r = [0u8; 10];
    r.copy_from_slice(&d[..10]);
    Uuid7::from_parts(ms, r)
}

pub fn sensor(name: &str) -> Uuid7 {
    uuid(&format!("sensor/{name}"), BASE_NS / 1_000_000 - 86_400_000)
}

pub fn time(offset_ms: u64) -> Timestamp {
    Timestamp::from_unix_nanos(BASE_NS + offset_ms * 1_000_000 + 123).unwrap()
}

pub fn sha_b64(s: &str) -> String {
    Hash256(Sha256::digest(s.as_bytes()).into()).to_b64()
}

pub fn obj(v: Value) -> Map<String, Value> {
    v.as_object().unwrap().clone()
}

/// The ten events of the reference chain: (kind, data).
pub fn standard_events() -> Vec<(Kind, Map<String, Value>)> {
    vec![
        (
            Kind::SensorStarted,
            obj(json!({"version": "0.1.0", "host": "build-01", "os": "linux"})),
        ),
        (
            Kind::ProcessExec,
            obj(
                json!({"pid": 4242, "ppid": 1, "path": "/usr/bin/git", "argv": ["git", "push", "--force"], "uid": 1000, "cwd": "/home/dev/repo"}),
            ),
        ),
        (
            Kind::FileOpen,
            obj(json!({"pid": 4242, "path": "/home/dev/repo/.env"})),
        ),
        (
            Kind::NetConnect,
            obj(
                json!({"pid": 4242, "proto": "tcp", "dst_ip": "203.0.113.7", "dst_port": 443, "dst_host": "example.com"}),
            ),
        ),
        (
            Kind::LlmRequest,
            obj(
                json!({"provider": "example", "model": "model-1", "request_id": "req-1", "body_sha256": sha_b64("request body"), "tokens_in": 1200, "tokens_out": 0}),
            ),
        ),
        (
            Kind::LlmResponse,
            obj(
                json!({"provider": "example", "model": "model-1", "request_id": "req-1", "body_sha256": sha_b64("response body"), "tokens_in": 1200, "tokens_out": 350}),
            ),
        ),
        (
            Kind::McpCall,
            obj(
                json!({"server": "filesystem", "tool": "delete_file", "call_id": "call-1", "args_sha256": sha_b64("{\"path\":\"logs\"}")}),
            ),
        ),
        (
            Kind::McpResult,
            obj(
                json!({"server": "filesystem", "tool": "delete_file", "call_id": "call-1", "result_sha256": sha_b64("ok")}),
            ),
        ),
        (
            Kind::FileWrite,
            obj(json!({"pid": 4242, "path": "/home/dev/repo/deploy.sh"})),
        ),
        (Kind::ProcessExit, obj(json!({"pid": 4242, "code": 0}))),
    ]
}

pub fn agent() -> Agent {
    Agent::new("agent-7f3a", "coding-agent")
}

/// Builds a chain of events for `sensor_name` from (kind, data) pairs.
pub fn build_chain(sensor_name: &str, specs: Vec<(Kind, Map<String, Value>)>) -> Vec<Event> {
    let s = sensor(sensor_name);
    let mut w = ChainWriter::new(s);
    specs
        .into_iter()
        .enumerate()
        .map(|(i, (kind, data))| {
            let i = i as u64;
            w.append(EventDraft {
                id: uuid(
                    &format!("event/{sensor_name}/{i}"),
                    BASE_NS / 1_000_000 + i * 10,
                ),
                time: time(i * 10),
                kind,
                agent: agent(),
                data,
            })
            .unwrap()
        })
        .collect()
}

pub fn checkpoint_at(events: &[Event], seq: u64, key_name: &str) -> Checkpoint {
    let e = events.iter().find(|e| e.seq == seq).unwrap();
    Checkpoint::sign(
        e.sensor,
        seq,
        e.entry_hash(),
        time(seq * 10 + 5),
        &key(key_name),
    )
    .unwrap()
}

/// A line of an export under construction.
#[derive(Clone)]
pub enum L {
    E(Event),
    C(Checkpoint),
    Raw(String),
}

impl L {
    pub fn text(&self) -> String {
        match self {
            L::E(e) => String::from_utf8(e.to_jcs()).unwrap(),
            L::C(c) => String::from_utf8(c.to_jcs()).unwrap(),
            L::Raw(s) => s.clone(),
        }
    }
}

pub fn export(lines: &[L]) -> String {
    let mut s = String::new();
    for l in lines {
        s.push_str(&l.text());
        s.push('\n');
    }
    s
}

/// e0..e4, cp4, e5..e9, cp9 for the given events and key.
pub fn standard_lines(ev: &[Event], key_name: &str) -> Vec<L> {
    let mut out = Vec::new();
    for e in &ev[..5] {
        out.push(L::E(e.clone()));
    }
    out.push(L::C(checkpoint_at(ev, 4, key_name)));
    for e in &ev[5..] {
        out.push(L::E(e.clone()));
    }
    out.push(L::C(checkpoint_at(ev, 9, key_name)));
    out
}

pub fn s1() -> Vec<Event> {
    build_chain("s1", standard_events())
}

pub fn s2_edge_events() -> Vec<(Kind, Map<String, Value>)> {
    vec![
        (
            Kind::SensorStarted,
            obj(json!({"version": "0.1.0", "host": "hôte-✓", "os": "windows"})),
        ),
        (
            Kind::parse("vendor.custom_event").unwrap(),
            obj(json!({
                "max": 9007199254740991u64,
                "min": -9007199254740991i64,
                "zero": 0,
                "neg": -1,
                "float_as_string": "0.1",
                "bools": [true, false, null],
                "empty": {"": "", "a": [], "o": {}},
            })),
        ),
        (
            Kind::parse("vendor.unicode").unwrap(),
            obj(json!({
                "\u{20ac}": "Euro Sign",
                "\r": "Carriage Return",
                "\n": "Newline",
                "1": "One",
                "\u{80}": "Control\u{7f}",
                "\u{1f602}": "Smiley",
                "\u{f6}": "Latin Small Letter O With Diaeresis",
                "\u{fb33}": "Hebrew Letter Dalet With Dagesh",
                "</script>": "Browser Challenge",
                "controls": "\u{0}\u{1}\u{8}\t\n\u{b}\u{c}\r\u{1f}",
                "escapes": "\"\\/",
                "separators": "\u{2028}\u{2029}",
                "nfc": "\u{e9}",
                "nfd": "e\u{301}",
                "bidi": "abc\u{202e}def",
                "astral": "\u{10ffff}\u{1d11e}",
            })),
        ),
        (
            Kind::ProcessExec,
            obj(
                json!({"pid": 1, "ppid": 0, "path": "C:\\Windows\\System32\\cmd.exe", "argv": ["cmd.exe", "/c", "echo \"hi\""], "uid": 0, "cwd": "C:\\", "future_member": {"nested": [[[1]]]}}),
            ),
        ),
        (
            Kind::SensorStopped,
            obj(json!({"version": "0.1.0", "host": "hôte-✓", "os": "windows"})),
        ),
    ]
}

pub fn s2() -> Vec<Event> {
    build_chain("s2", s2_edge_events())
}

pub fn keys_file() -> TrustedKeys {
    let mut t = TrustedKeys::new();
    t.insert(sensor("s1"), pk("s1"));
    t.insert(sensor("s2"), pk("s2"));
    // Sensor s3 rotated from s3 to s3-next at seq 5: s3 may sign positions
    // 0 to 4 only.
    t.insert_range(
        sensor("s3"),
        pk("s3"),
        KeyValidity {
            from_seq: 0,
            until_seq: Some(4),
        },
    );
    t.insert_range(
        sensor("s3"),
        pk("s3-next"),
        KeyValidity {
            from_seq: 5,
            until_seq: None,
        },
    );
    t
}

/// Platform receipts: sensor s1 stored up to seq 9, checkpoint at seq 9
/// (valid-chain.jsonl), signed by the `platform` key.
pub fn receipts_file() -> String {
    let ev = s1();
    let r = Receipt::sign(
        sensor("s1"),
        9,
        9,
        ev[9].entry_hash(),
        time(200),
        &key("platform"),
    )
    .unwrap();
    format!("{}\n", String::from_utf8(r.to_jcs()).unwrap())
}

/// A certificate request for an Ed25519 TLS key derived from the seed
/// (`key/tls`), subject "undenia test vector". Ed25519 is deterministic, so
/// this is the exact output of any conforming PKCS #10 encoder.
pub const ENROLL_CSR_PEM: &str = "-----BEGIN CERTIFICATE REQUEST-----
MIGdMFECAQAwHjEcMBoGA1UEAwwTdW5kZW5pYSB0ZXN0IHZlY3RvcjAqMAUGAytl
cAMhAF5Rt7/UnE/sd6ZhXnTqdJI7MS6kXa+m9Pq1QeNNDdx+oAAwBQYDK2VwA0EA
Md8xLupSM9bYojHMU0nbbrJOMOIbyEmCzzPU5XeNqSeYX3KP5T6vFGuLEjhpZs5k
6unVJUu8PsQ+LAHOFXVjAA==
-----END CERTIFICATE REQUEST-----
";

/// Token of the enrolment proof vector (not a real token).
pub const ENROLL_TOKEN: &str = "und_enr_NOT-A-REAL-TOKEN-test-vector";

/// Sensor s3: the standard events with a rotation from s3 to s3-next at seq 5.
pub fn s3_rotated() -> Vec<Event> {
    let mut specs = standard_events();
    let rot = KeyRotation::sign(&sensor("s3"), &key("s3"), pk("s3-next"));
    specs[5] = (Kind::SensorKeyRotated, rot.to_data());
    build_chain("s3", specs)
}

/// Events forged for `sensor_name` from `start_seq`, chained after `prev`.
pub fn forged_segment(sensor_name: &str, start_seq: u64, prev: Hash256, n: u64) -> Vec<Event> {
    let mut w = ChainWriter::resume(sensor(sensor_name), start_seq, prev).unwrap();
    (start_seq..start_seq + n)
        .map(|i| {
            w.append(EventDraft {
                id: uuid(
                    &format!("forged/{sensor_name}/{i}"),
                    BASE_NS / 1_000_000 + i * 10,
                ),
                time: time(i * 10),
                kind: Kind::ProcessExec,
                agent: agent(),
                data: obj(json!({"pid": 666, "ppid": 1, "path": "/bin/innocent",
                                 "argv": ["innocent"], "uid": 1000, "cwd": "/"})),
            })
            .unwrap()
        })
        .collect()
}

/// A checkpoint at `seq` with an arbitrary head.
pub fn checkpoint_head(sensor_name: &str, seq: u64, head: Hash256, key_name: &str) -> Checkpoint {
    Checkpoint::sign(
        sensor(sensor_name),
        seq,
        head,
        time(seq * 10 + 5),
        &key(key_name),
    )
    .unwrap()
}

/// Re-encodes a checkpoint line with one signature bit flipped.
pub fn flip_sig(c: &Checkpoint) -> Checkpoint {
    let mut c = c.clone();
    c.sig.0[10] ^= 0x01;
    c
}

pub struct Vector {
    pub name: &'static str,
    pub description: &'static str,
    pub content: String,
}

/// Every export vector.
pub fn vectors() -> Vec<Vector> {
    let ev = s1();
    let std_lines = standard_lines(&ev, "s1");
    let mut v = Vec::new();

    v.push(Vector {
        name: "valid-chain.jsonl",
        description: "Ten events of one sensor with checkpoints at seq 4 and 9.",
        content: export(&std_lines),
    });

    // Two sensors interleaved.
    let e2 = s2();
    let mut two = Vec::new();
    let s2_lines: Vec<L> = e2
        .iter()
        .map(|e| L::E(e.clone()))
        .chain(std::iter::once(L::C(checkpoint_at(&e2, 4, "s2"))))
        .collect();
    let mut it2 = s2_lines.into_iter();
    for l in &std_lines {
        two.push(l.clone());
        if let Some(x) = it2.next() {
            two.push(x);
        }
    }
    two.extend(it2);
    v.push(Vector {
        name: "valid-two-sensors.jsonl",
        description: "Two sensors whose lines are interleaved; each chain is verified separately.",
        content: export(&two),
    });

    v.push(Vector {
        name: "valid-jcs-edge-cases.jsonl",
        description: "Unicode keys and strings, control characters, integers at ±(2^53−1), unknown kinds and unknown data members.",
        content: export(
            &e2.iter()
                .map(|e| L::E(e.clone()))
                .chain(std::iter::once(L::C(checkpoint_at(&e2, 4, "s2"))))
                .collect::<Vec<_>>(),
        ),
    });

    // Segment starting at seq 5, anchored by the checkpoint at 4.
    v.push(Vector {
        name: "valid-segment.jsonl",
        description: "A segment starting at seq 5, anchored by the checkpoint at seq 4.",
        content: export(&std_lines[5..]),
    });

    // Key rotation at seq 5 from s1 to s1-next.
    let mut specs = standard_events();
    let rot = KeyRotation::sign(&sensor("s1"), &key("s1"), pk("s1-next"));
    specs[5] = (Kind::SensorKeyRotated, rot.to_data());
    let rev = build_chain("s1", specs);
    let mut rot_lines = Vec::new();
    for e in &rev[..5] {
        rot_lines.push(L::E(e.clone()));
    }
    rot_lines.push(L::C(checkpoint_at(&rev, 4, "s1")));
    for e in &rev[5..] {
        rot_lines.push(L::E(e.clone()));
    }
    rot_lines.push(L::C(checkpoint_at(&rev, 9, "s1-next")));
    v.push(Vector {
        name: "valid-key-rotation.jsonl",
        description: "The sensor rotates its key at seq 5 (sensor.key_rotated signed by the old key); the checkpoint at seq 9 uses the new key, which is not in keys.json.",
        content: export(&rot_lines),
    });

    // Modified event (seq 3, line 4): seq 4 no longer links.
    let mut m = std_lines.clone();
    if let L::E(e) = &mut m[3] {
        e.data.insert("dst_port".into(), json!(22));
    }
    v.push(Vector {
        name: "tampered-modified.jsonl",
        description: "dst_port of the event at seq 3 (line 4) changed from 443 to 22: the event at seq 4 (line 5) no longer links to it.",
        content: export(&m),
    });

    // Modified last event: only the checkpoint reveals it.
    let mut m = std_lines.clone();
    if let L::E(e) = &mut m[10] {
        e.data.insert("code".into(), json!(1));
    }
    v.push(Vector {
        name: "tampered-modified-last.jsonl",
        description: "The exit code of the last event (seq 9, line 11) changed: the checkpoint at line 12 no longer matches.",
        content: export(&m),
    });

    // Deleted event seq 6 (line 8).
    let mut d = std_lines.clone();
    d.remove(7);
    v.push(Vector {
        name: "tampered-deleted.jsonl",
        description: "The event at seq 6 (line 8) was deleted.",
        content: export(&d),
    });

    // Inserted forged event with seq 6 after seq 5.
    let mut ins = std_lines.clone();
    let mut forged = ev[6].clone();
    forged.id = uuid("forged", BASE_NS / 1_000_000 + 61);
    forged.kind = Kind::FileDelete;
    forged.data = obj(json!({"pid": 4242, "path": "/var/log/agent.log"}));
    ins.insert(7, L::E(forged));
    v.push(Vector {
        name: "tampered-inserted.jsonl",
        description: "A forged event with seq 6 was inserted at line 8, before the real event at seq 6 (now line 9).",
        content: export(&ins),
    });

    // Reordered: seq 6 and 7 swapped.
    let mut r = std_lines.clone();
    r.swap(7, 8);
    v.push(Vector {
        name: "tampered-reordered.jsonl",
        description: "The events at seq 6 and 7 (lines 8 and 9) were swapped.",
        content: export(&r),
    });

    // Bad signature on the last checkpoint.
    let mut b = std_lines.clone();
    if let L::C(c) = &b[11] {
        let f = flip_sig(c);
        b[11] = L::C(f);
    }
    v.push(Vector {
        name: "tampered-bad-signature.jsonl",
        description: "One bit of the signature of the checkpoint at seq 9 (line 12) was flipped.",
        content: export(&b),
    });

    // Fork: a second, validly signed checkpoint at seq 9 with another head.
    let mut fork_specs = standard_events();
    fork_specs[9] = (Kind::ProcessExit, obj(json!({"pid": 4242, "code": 137})));
    let fork_ev = build_chain("s1", fork_specs);
    let mut f = std_lines.clone();
    f.push(L::C(checkpoint_at(&fork_ev, 9, "s1")));
    v.push(Vector {
        name: "tampered-fork.jsonl",
        description: "Two checkpoints signed by the sensor key disagree on the head at seq 9 (lines 12 and 13): the sensor signed two different histories.",
        content: export(&f),
    });

    // Rollback: the checkpoint at seq 4 again after the one at seq 9.
    let mut rb = std_lines.clone();
    rb.push(L::C(checkpoint_at(&ev, 4, "s1")));
    v.push(Vector {
        name: "tampered-rollback.jsonl",
        description: "A checkpoint at seq 4 (line 13) appears after the checkpoint at seq 9.",
        content: export(&rb),
    });

    // Segment without anchor.
    v.push(Vector {
        name: "tampered-unanchored-segment.jsonl",
        description: "The export starts at seq 5 without the checkpoint at seq 4: events 0 to 4 were cut without anchor.",
        content: export(&std_lines[6..]),
    });

    // Untrusted key.
    v.push(Vector {
        name: "tampered-untrusted-key.jsonl",
        description: "Valid chain, but every checkpoint is signed by a key that is not registered for the sensor. Intact without --keys (embedded keys), tampered with keys.json.",
        content: export(&standard_lines(&ev, "attacker")),
    });

    // Key change without rotation.
    let mut km = std_lines.clone();
    km[11] = L::C(checkpoint_at(&ev, 9, "s1-next"));
    v.push(Vector {
        name: "tampered-key-mismatch.jsonl",
        description: "The checkpoint at seq 9 (line 12) is signed by another key without a sensor.key_rotated event.",
        content: export(&km),
    });

    // Malformed line.
    let mut ml = std_lines.clone();
    let mut val = ev[2].to_value();
    val.as_object_mut()
        .unwrap()
        .insert("note".into(), json!("added"));
    ml[2] = L::Raw(undenia_format::jcs::to_string(&val));
    v.push(Vector {
        name: "tampered-malformed-line.jsonl",
        description:
            "The event at seq 2 (line 3) has an extra top-level member, which the format forbids.",
        content: export(&ml),
    });

    // Unsigned tail.
    v.push(Vector {
        name: "incomplete-unsigned-tail.jsonl",
        description: "No checkpoint after seq 4: events 5 to 9 are not signed.",
        content: export(&std_lines[..11]),
    });

    // Declared gap: sensor lost seq 5..=6 and says so at seq 8.
    let mut gspecs = standard_events();
    gspecs[8] = (
        Kind::SensorGap,
        obj(json!({"from_seq": 5, "to_seq": 6, "reason": "buffer_overflow"})),
    );
    let gev = build_chain("s1", gspecs);
    let gl = standard_lines(&gev, "s1");
    let gl: Vec<L> = gl
        .into_iter()
        .enumerate()
        .filter(|(i, _)| *i != 6 && *i != 7)
        .map(|(_, l)| l)
        .collect();
    v.push(Vector {
        name: "incomplete-sensor-gap.jsonl",
        description: "Events at seq 5 and 6 are missing; the sensor declared their loss with a signed sensor.gap event at seq 8.",
        content: export(&gl),
    });

    // Anchored gap.
    let mut ag: Vec<L> = std_lines[..6].to_vec();
    ag.push(L::C(checkpoint_at(&ev, 6, "s1")));
    ag.extend(std_lines[8..].iter().cloned());
    v.push(Vector {
        name: "tampered-anchored-gap.jsonl",
        description: "Events at seq 5 and 6 were removed; the next segment starts at the valid checkpoint at seq 6, but nothing signed explains the hole: an unexplained deletion.",
        content: export(&ag),
    });

    // Truncated: last two events removed, checkpoint at 9 kept.
    let mut tr: Vec<L> = std_lines[..9].to_vec();
    tr.push(std_lines[11].clone());
    v.push(Vector {
        name: "incomplete-truncated.jsonl",
        description: "Events at seq 8 and 9 were removed but the checkpoint at seq 9 is still there: signed events are missing.",
        content: export(&tr),
    });

    // Sensor s3 rotated from s3 to s3-next at seq 5 (keys.json says so).
    let r3 = s3_rotated();
    let mut r3_lines = Vec::new();
    for e in &r3[..5] {
        r3_lines.push(L::E(e.clone()));
    }
    r3_lines.push(L::C(checkpoint_at(&r3, 4, "s3")));
    for e in &r3[5..] {
        r3_lines.push(L::E(e.clone()));
    }
    r3_lines.push(L::C(checkpoint_at(&r3, 9, "s3-next")));
    v.push(Vector {
        name: "valid-retired-key-rotation.jsonl",
        description: "Sensor s3 rotates its key at seq 5; keys.json gives s3 the positions 0 to 4 and s3-next the positions from 5.",
        content: export(&r3_lines),
    });

    // Only a forged segment, signed by the retired key s3: nothing in the
    // export shows the rotation, the keys file does.
    let fake = Hash256(derive("forged-head"));
    let forged = forged_segment("s3", 7, fake, 3);
    let mut f_lines = vec![L::C(checkpoint_head("s3", 6, fake, "s3"))];
    f_lines.extend(forged.iter().cloned().map(L::E));
    f_lines.push(L::C(checkpoint_at(&forged, 9, "s3")));
    v.push(Vector {
        name: "tampered-retired-key.jsonl",
        description: "A segment from seq 7, anchored at seq 6 and signed at seq 9 by s3, which keys.json retired after seq 4: consistent on its own, rejected with the keys file.",
        content: export(&f_lines),
    });

    // The real chain up to the rotation, then a hole and history forged
    // with the retired key.
    let mut rf: Vec<L> = r3_lines[..7].to_vec(); // e0..e4, cp4 (s3), e5 (rotation)
    rf.push(L::E(r3[6].clone()));
    rf.push(L::C(checkpoint_at(&r3, 6, "s3-next")));
    let forged = forged_segment("s3", 8, fake, 2);
    rf.push(L::C(checkpoint_head("s3", 7, fake, "s3")));
    rf.extend(forged.iter().cloned().map(L::E));
    rf.push(L::C(checkpoint_at(&forged, 9, "s3")));
    v.push(Vector {
        name: "tampered-retired-key-after-rotation.jsonl",
        description: "The chain of s3 up to seq 6 (rotation to s3-next at seq 5), then a segment from seq 8 anchored at seq 7 and signed by the retired key s3.",
        content: export(&rf),
    });

    // Best-effort capture (SPEC §6 `completeness`): a sensor in user-space
    // capture mode marks the events it observed by sampling.
    let be = build_chain("s1", best_effort_events());
    v.push(Vector {
        name: "valid-best-effort-capture.jsonl",
        description: "Six events of s1 recorded in user-space capture mode: four carry data.completeness = best_effort (informative finding best_effort_capture), one says exhaustive and one has no completeness member. Status intact.",
        content: export(&[
            L::E(be[0].clone()),
            L::E(be[1].clone()),
            L::E(be[2].clone()),
            L::E(be[3].clone()),
            L::E(be[4].clone()),
            L::E(be[5].clone()),
            L::C(checkpoint_at(&be, 5, "s1")),
        ]),
    });

    v
}

/// Events of a sensor in best-effort capture mode: (kind, data).
pub fn best_effort_events() -> Vec<(Kind, Map<String, Value>)> {
    vec![
        (
            Kind::SensorStarted,
            obj(
                json!({"version": "0.1.0", "host": "mac-01", "os": "macos", "capture_mode": "userspace", "completeness": "best_effort"}),
            ),
        ),
        (
            Kind::ProcessExec,
            obj(
                json!({"pid": 501, "ppid": 1, "path": "/usr/local/bin/claude", "argv": ["claude"], "uid": 501, "cwd": "/Users/dev/repo", "completeness": "best_effort"}),
            ),
        ),
        (
            Kind::FileWrite,
            obj(
                json!({"pid": 501, "path": "/Users/dev/repo/main.rs", "completeness": "best_effort"}),
            ),
        ),
        (
            Kind::LlmRequest,
            obj(
                json!({"provider": "example", "model": "model-1", "request_id": "req-2", "body_sha256": sha_b64("request body"), "tokens_in": 10, "tokens_out": 0}),
            ),
        ),
        (
            Kind::NetConnect,
            obj(
                json!({"pid": 501, "proto": "tcp", "dst_ip": "203.0.113.7", "dst_port": 443, "completeness": "exhaustive"}),
            ),
        ),
        (
            Kind::ProcessExit,
            obj(json!({"pid": 501, "code": 0, "completeness": "best_effort"})),
        ),
    ]
}

/// Lines that every parser MUST reject: (name, line).
pub fn invalid_lines() -> Vec<(&'static str, String)> {
    let ev = s1();
    let good = ev[1].to_value();
    let good_text = undenia_format::jcs::to_string(&good);
    let set = |k: &str, val: Value| {
        let mut v = good.clone();
        v.as_object_mut().unwrap().insert(k.into(), val);
        undenia_format::jcs::to_string(&v)
    };
    let set_data = |k: &str, raw: &str| {
        // Insert a raw JSON token into data, bypassing serde_json.
        good_text.replacen("\"data\":{", &format!("\"data\":{{\"{k}\":{raw},"), 1)
    };
    let remove = |k: &str| {
        let mut v = good.clone();
        v.as_object_mut().unwrap().remove(k);
        undenia_format::jcs::to_string(&v)
    };
    let prev = ev[1].prev.to_b64();
    let cp = checkpoint_at(&ev, 4, "s1").to_value();
    let cp_set = |k: &str, val: Value| {
        let mut v = cp.clone();
        v.as_object_mut().unwrap().insert(k.into(), val);
        undenia_format::jcs::to_string(&v)
    };
    let mut deep = String::new();
    for _ in 0..70 {
        deep.push('[');
    }
    for _ in 0..70 {
        deep.push(']');
    }
    vec![
        ("extra-top-level-member", set("extra", json!(1))),
        ("missing-prev", remove("prev")),
        ("missing-agent", remove("agent")),
        ("version-2", set("v", json!(2))),
        ("seq-negative", set("seq", json!(-1))),
        ("seq-too-large", set("seq", json!(9007199254740992u64))),
        ("seq-as-string", set("seq", json!("1"))),
        ("float-in-data", set_data("f", "1.5")),
        ("integer-with-fraction-in-data", set_data("f", "1.0")),
        ("exponent-in-data", set_data("f", "1e2")),
        ("negative-zero-in-data", set_data("f", "-0")),
        (
            "integer-above-2^53-1-in-data",
            set_data("f", "9007199254740992"),
        ),
        (
            "integer-below-minus-2^53+1-in-data",
            set_data("f", "-9007199254740992"),
        ),
        (
            "duplicate-member",
            good_text.replacen("\"kind\":", "\"kind\":\"file.open\",\"kind\":", 1),
        ),
        (
            "duplicate-member-escaped",
            good_text.replacen("\"kind\":", "\"kind\":\"file.open\",\"\\u006bind\":", 1),
        ),
        ("lone-surrogate", set_data("s", "\"\\ud800\"")),
        ("nesting-too-deep", set_data("d", &deep)),
        (
            "uuid-v4",
            set("id", json!("0193a1b2-c3d4-4fff-bfff-ffffffffffff")),
        ),
        (
            "uuid-uppercase",
            set("id", json!(ev[1].id.to_string().to_uppercase())),
        ),
        (
            "uuid-no-hyphens",
            set("id", json!(ev[1].id.to_string().replace('-', ""))),
        ),
        (
            "time-without-nanoseconds",
            set("time", json!("2026-12-08T16:21:00Z")),
        ),
        (
            "time-milliseconds",
            set("time", json!("2026-12-08T16:21:00.000Z")),
        ),
        (
            "time-with-offset",
            set("time", json!("2026-12-08T16:21:00.000000000+00:00")),
        ),
        (
            "time-invalid-date",
            set("time", json!("2026-02-30T16:21:00.000000000Z")),
        ),
        (
            "time-leap-second",
            set("time", json!("2026-12-31T23:59:60.000000000Z")),
        ),
        ("prev-padded", set("prev", json!(format!("{prev}=")))),
        (
            "prev-standard-alphabet",
            set(
                "prev",
                json!(prev.replace('-', "+").replace('_', "/") + "+"),
            ),
        ),
        ("prev-wrong-length", set("prev", json!("AAAA"))),
        (
            "prev-non-canonical-trailing-bits",
            set("prev", json!("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB")),
        ),
        ("kind-uppercase", set("kind", json!("Process.Exec"))),
        ("kind-empty", set("kind", json!(""))),
        (
            "agent-extra-member",
            set("agent", json!({"id": "a", "name": "", "role": "x"})),
        ),
        (
            "agent-empty-id",
            set("agent", json!({"id": "", "name": ""})),
        ),
        ("data-not-object", set("data", json!([1, 2]))),
        ("top-level-array", "[]".into()),
        ("trailing-garbage", format!("{good_text} x")),
        ("checkpoint-unknown-type", cp_set("type", json!("anchor"))),
        ("checkpoint-extra-member", cp_set("note", json!("x"))),
        ("checkpoint-short-signature", cp_set("sig", json!("AAAA"))),
    ]
}

/// JCS cases: (name, non-canonical input, canonical output).
pub fn jcs_cases() -> Vec<(&'static str, &'static str, &'static str)> {
    vec![
        (
            "whitespace",
            " { \"b\" : 1 ,\n\t\"a\" : [ 1 , 2 ] } ",
            r#"{"a":[1,2],"b":1}"#,
        ),
        (
            "utf16-key-order",
            r#"{"\ufb33":1,"\ud83d\ude02":2,"a":3,"A":4,"":5}"#,
            "{\"\":5,\"A\":4,\"a\":3,\"\u{1f602}\":2,\"\u{fb33}\":1}",
        ),
        (
            "unescape",
            r#""\u00e9\/\u0041\u20ac""#,
            "\"\u{e9}/A\u{20ac}\"",
        ),
        (
            "control-escapes",
            r#""\u0000\u0008\u0009\u000a\u000c\u000d\u001F\u007f""#,
            "\"\\u0000\\b\\t\\n\\f\\r\\u001f\u{7f}\"",
        ),
        (
            "line-separators-literal",
            r#""\u2028\u2029""#,
            "\"\u{2028}\u{2029}\"",
        ),
        (
            "integers",
            "[0,-1,9007199254740991,-9007199254740991]",
            "[0,-1,9007199254740991,-9007199254740991]",
        ),
        ("literals", "[true,false,null]", "[true,false,null]"),
        (
            "nested-sort",
            r#"{"z":{"y":1,"x":2},"a":{}}"#,
            r#"{"a":{},"z":{"x":2,"y":1}}"#,
        ),
    ]
}
