// SPDX-License-Identifier: Apache-2.0

//! Property tests: valid chains always verify; any change to an event is
//! detected; the verifier never panics on arbitrary input.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use proptest::prelude::*;
use serde_json::{Map, Value};
use undenia_format::ed25519_dalek::SigningKey;
use undenia_format::{
    jcs, json::parse_strict, verify_export, Agent, ChainWriter, EventDraft, Kind, Line, PublicKey,
    Status, Timestamp, TrustedKeys, Uuid7, VerifyOptions, MAX_SAFE_INTEGER,
};

const MAX: i64 = MAX_SAFE_INTEGER as i64;

fn json_value() -> impl Strategy<Value = Value> {
    let leaf = prop_oneof![
        Just(Value::Null),
        any::<bool>().prop_map(Value::Bool),
        (-MAX..=MAX).prop_map(Value::from),
        any::<String>().prop_map(Value::String),
    ];
    leaf.prop_recursive(3, 24, 4, |inner| {
        prop_oneof![
            prop::collection::vec(inner.clone(), 0..4).prop_map(Value::Array),
            prop::collection::btree_map(any::<String>(), inner, 0..4)
                .prop_map(|m| Value::Object(m.into_iter().collect())),
        ]
    })
}

fn data() -> impl Strategy<Value = Map<String, Value>> {
    prop::collection::btree_map("[a-z_]{1,8}|\\PC{0,6}", json_value(), 0..4)
        .prop_map(|m| m.into_iter().collect())
}

#[derive(Debug, Clone)]
struct Spec {
    datas: Vec<Map<String, Value>>,
    /// Checkpoint after event i when true (the last event always gets one).
    cps: Vec<bool>,
    key_seed: [u8; 32],
    sensor_rand: [u8; 10],
}

fn spec() -> impl Strategy<Value = Spec> {
    (1usize..16)
        .prop_flat_map(|n| {
            (
                prop::collection::vec(data(), n),
                prop::collection::vec(any::<bool>(), n),
                any::<[u8; 32]>(),
                any::<[u8; 10]>(),
            )
        })
        .prop_map(|(datas, cps, key_seed, sensor_rand)| Spec {
            datas,
            cps,
            key_seed,
            sensor_rand,
        })
}

/// Builds the export lines and the keys of a valid chain.
fn build(spec: &Spec) -> (Vec<String>, TrustedKeys, Vec<bool>) {
    let sensor = Uuid7::from_parts(1_796_000_000_000, spec.sensor_rand);
    let key = SigningKey::from_bytes(&spec.key_seed);
    let mut w = ChainWriter::new(sensor);
    let mut lines = Vec::new();
    let mut is_event = Vec::new();
    let n = spec.datas.len();
    for (i, d) in spec.datas.iter().enumerate() {
        let e = w
            .append(EventDraft {
                id: Uuid7::from_parts(1_796_000_000_000 + i as u64, [i as u8; 10]),
                time: Timestamp::from_unix_nanos(1_796_000_000_000_000_000 + i as u64).unwrap(),
                kind: Kind::parse("test.event").unwrap(),
                agent: Agent::new("a", "agent"),
                data: d.clone(),
            })
            .unwrap();
        lines.push(String::from_utf8(e.to_jcs()).unwrap());
        is_event.push(true);
        if spec.cps[i] || i == n - 1 {
            let cp = w
                .checkpoint(
                    Timestamp::from_unix_nanos(1_796_000_000_000_000_000).unwrap(),
                    &key,
                )
                .unwrap();
            lines.push(String::from_utf8(cp.to_jcs()).unwrap());
            is_event.push(false);
        }
    }
    let mut keys = TrustedKeys::new();
    keys.insert(sensor, PublicKey::from(&key.verifying_key()));
    (lines, keys, is_event)
}

fn join(lines: &[String]) -> Vec<u8> {
    let mut s = lines.join("\n");
    s.push('\n');
    s.into_bytes()
}

fn status(bytes: &[u8], keys: Option<&TrustedKeys>) -> Status {
    let opts = VerifyOptions {
        trusted_keys: keys.cloned(),
        ..VerifyOptions::default()
    };
    verify_export(bytes, opts).unwrap().status
}

proptest! {
    #![proptest_config(ProptestConfig { cases: 64, ..ProptestConfig::default() })]

    #[test]
    fn valid_chains_always_verify(spec in spec()) {
        let (lines, keys, _) = build(&spec);
        let bytes = join(&lines);
        prop_assert_eq!(status(&bytes, None), Status::Intact);
        prop_assert_eq!(status(&bytes, Some(&keys)), Status::Intact);
    }

    #[test]
    fn any_byte_change_in_an_event_is_detected(
        spec in spec(),
        pick in any::<prop::sample::Index>(),
        pos in any::<prop::sample::Index>(),
        new_byte in any::<u8>(),
    ) {
        let (mut lines, keys, is_event) = build(&spec);
        let events: Vec<usize> = (0..lines.len()).filter(|&i| is_event[i]).collect();
        let li = events[pick.index(events.len())];
        let mut bytes = lines[li].clone().into_bytes();
        let bi = pos.index(bytes.len());
        prop_assume!(bytes[bi] != new_byte);
        bytes[bi] = new_byte;
        // A change that keeps the same JSON value (e.g. hex digit case in a
        // \u escape) does not alter the evidence.
        if let Ok(l) = Line::parse(&bytes) {
            prop_assume!(l.to_jcs() != lines[li].as_bytes());
        }
        lines[li] = String::from_utf8_lossy(&bytes).into_owned();
        let mut export = lines[..li].join("\n").into_bytes();
        if li > 0 { export.push(b'\n'); }
        export.extend_from_slice(&bytes);
        export.push(b'\n');
        export.extend_from_slice(lines[li + 1..].join("\n").as_bytes());
        export.push(b'\n');
        prop_assert_ne!(status(&export, None), Status::Intact);
        prop_assert_ne!(status(&export, Some(&keys)), Status::Intact);
    }

    #[test]
    fn any_byte_change_in_a_checkpoint_is_detected(
        spec in spec(),
        pick in any::<prop::sample::Index>(),
        pos in any::<prop::sample::Index>(),
        new_byte in any::<u8>(),
    ) {
        let (mut lines, keys, is_event) = build(&spec);
        let cps: Vec<usize> = (0..lines.len()).filter(|&i| !is_event[i]).collect();
        let li = cps[pick.index(cps.len())];
        let mut bytes = lines[li].clone().into_bytes();
        let bi = pos.index(bytes.len());
        prop_assume!(bytes[bi] != new_byte && new_byte != b'\n');
        bytes[bi] = new_byte;
        prop_assume!(std::str::from_utf8(&bytes).is_ok());
        lines[li] = String::from_utf8(bytes).unwrap();
        // Every byte of a canonical checkpoint is covered by the signature or
        // is the signature itself (base64url has a single accepted encoding).
        let s = status(&join(&lines), Some(&keys));
        prop_assert_ne!(s, Status::Intact);
    }

    #[test]
    fn deleting_any_event_is_detected(spec in spec(), pick in any::<prop::sample::Index>()) {
        let (mut lines, keys, is_event) = build(&spec);
        let events: Vec<usize> = (0..lines.len()).filter(|&i| is_event[i]).collect();
        let i = events[pick.index(events.len())];
        // Removing the event at seq 0 when a checkpoint follows it leaves a
        // valid segment export starting at seq 1, anchored by that checkpoint
        // (SPEC §7): a cut at a checkpoint boundary, reported via first_seq.
        prop_assume!(!(i == 0 && !is_event[1]));
        lines.remove(i);
        prop_assert_ne!(status(&join(&lines), Some(&keys)), Status::Intact);
    }

    #[test]
    fn swapping_two_events_is_detected(
        spec in spec(),
        a in any::<prop::sample::Index>(),
        b in any::<prop::sample::Index>(),
    ) {
        let (mut lines, keys, is_event) = build(&spec);
        let events: Vec<usize> = (0..lines.len()).filter(|&i| is_event[i]).collect();
        let (i, j) = (events[a.index(events.len())], events[b.index(events.len())]);
        prop_assume!(i != j && lines[i] != lines[j]);
        lines.swap(i, j);
        prop_assert_ne!(status(&join(&lines), Some(&keys)), Status::Intact);
    }

    #[test]
    fn dropping_the_last_checkpoint_is_incomplete(spec in spec()) {
        let (mut lines, keys, _) = build(&spec);
        lines.pop();
        // Without the final checkpoint the last event is unsigned.
        prop_assert_eq!(status(&join(&lines), Some(&keys)), Status::Incomplete);
    }

    #[test]
    fn verifier_never_panics_on_mutations(
        spec in spec(),
        cuts in prop::collection::vec((any::<prop::sample::Index>(), any::<u8>()), 0..8),
    ) {
        let (lines, _, _) = build(&spec);
        let mut bytes = join(&lines);
        for (i, b) in cuts {
            let k = i.index(bytes.len());
            bytes[k] = b;
        }
        let _ = verify_export(&bytes, VerifyOptions::default()).unwrap();
    }

    #[test]
    fn verifier_never_panics_on_noise(bytes in prop::collection::vec(any::<u8>(), 0..2048)) {
        let _ = verify_export(&bytes, VerifyOptions::default()).unwrap();
    }

    #[test]
    fn jcs_is_idempotent(v in json_value()) {
        let once = jcs::to_vec(&v);
        let parsed = parse_strict(&once).unwrap();
        prop_assert_eq!(&parsed, &v);
        prop_assert_eq!(jcs::to_vec(&parsed), once);
    }
}
