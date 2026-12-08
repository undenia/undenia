// SPDX-License-Identifier: Apache-2.0

//! Edge cases of the streaming verifier not covered by the vectors.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use serde_json::json;
use support::*;
use undenia_format::verify::{FindingCode, MAX_PENDING_CHECKPOINTS, MAX_SENSORS};
use undenia_format::{
    verify_export, verify_reader, Checkpoint, Event, Hash256, KeyRotation, Kind, PublicKey, Report,
    SignatureBytes, Status, TrustedKeys, Uuid7, VerifyError, VerifyOptions,
};

fn run(lines: &[L], keys: Option<TrustedKeys>) -> Report {
    verify_export(
        export(lines).as_bytes(),
        VerifyOptions {
            trusted_keys: keys,
            ..VerifyOptions::default()
        },
    )
    .unwrap()
}

fn codes(r: &Report) -> Vec<FindingCode> {
    r.findings.iter().map(|f| f.code).collect()
}

fn ev_lines(ev: &[Event]) -> Vec<L> {
    ev.iter().map(|e| L::E(e.clone())).collect()
}

#[test]
fn first_event_must_have_zero_prev() {
    let mut ev = s1();
    ev[0].prev = Hash256([1; 32]);
    let r = run(&[L::E(ev[0].clone())], None);
    assert_eq!(
        codes(&r),
        vec![FindingCode::ChainBroken, FindingCode::UnsignedEvents]
    );
    assert_eq!(r.status, Status::Tampered);
    assert_eq!(r.exit_code(), 2);
}

#[test]
fn anchored_start_must_link() {
    let ev = s1();
    let mut lines = vec![L::C(checkpoint_at(&ev, 3, "s1"))];
    lines.extend(ev_lines(&ev[5..]));
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    let r = run(&lines, None);
    // seq 4 is the anchor's next event; starting at 5 is an unanchored hole.
    assert!(codes(&r).contains(&FindingCode::UndeclaredGap));

    let mut cp4 = checkpoint_at(&ev, 4, "s1");
    let mut lines = vec![L::C(cp4.clone())];
    lines.extend(ev_lines(&ev[5..]));
    cp4 = Checkpoint::sign(cp4.sensor, 4, Hash256([9; 32]), cp4.time, &key("s1")).unwrap();
    lines[0] = L::C(cp4);
    let r = run(&lines, None);
    assert!(
        codes(&r).contains(&FindingCode::ChainBroken),
        "{:?}",
        r.findings
    );
}

#[test]
fn duplicate_checkpoint_is_harmless() {
    let ev = s1();
    let mut lines = standard_lines(&ev, "s1");
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    let r = run(&lines, Some(keys_file()));
    assert_eq!(r.status, Status::Intact, "{:?}", r.findings);
    assert_eq!(r.sensors[0].checkpoints, 2);
    assert_eq!(r.checkpoints, 3);
    assert_eq!(r.first_tampered(), None);
}

#[test]
fn malformed_gap_event_is_incomplete() {
    let mut specs = standard_events();
    specs[5] = (
        Kind::SensorGap,
        obj(json!({"from_seq": 9, "to_seq": 1, "reason": "x"})),
    );
    let ev = build_chain("s1", specs);
    let r = run(&standard_lines(&ev, "s1"), None);
    assert_eq!(codes(&r), vec![FindingCode::MalformedGapEvent]);
    assert_eq!(r.status, Status::Incomplete);
}

#[test]
fn unsigned_gap_declaration_does_not_excuse_a_hole() {
    let mut specs = standard_events();
    specs[8] = (
        Kind::SensorGap,
        obj(json!({"from_seq": 5, "to_seq": 6, "reason": "forged"})),
    );
    let ev = build_chain("s1", specs);
    // e0..e4, cp4, e7, e8 (gap), e9 — no checkpoint covers the declaration.
    let mut lines = standard_lines(&ev, "s1")[..6].to_vec();
    lines.extend(ev_lines(&ev[7..]));
    let r = run(&lines, None);
    let c = codes(&r);
    assert!(c.contains(&FindingCode::UndeclaredGap), "{c:?}");
    assert!(c.contains(&FindingCode::DeclaredGap), "{c:?}");
    assert!(!r.sensors[0].declared_gaps[0].signed);
    assert_eq!(r.status, Status::Tampered);
}

#[test]
fn pre_chain_loss_is_declared_on_itself() {
    let mut specs = standard_events();
    specs[6] = (
        Kind::SensorGap,
        obj(json!({"from_seq": 6, "to_seq": 6, "reason": "ring_buffer_overflow", "lost": 12})),
    );
    let ev = build_chain("s1", specs);
    let r = run(&standard_lines(&ev, "s1"), Some(keys_file()));
    assert_eq!(codes(&r), vec![FindingCode::DeclaredGap]);
    assert!(r.sensors[0].declared_gaps[0].signed);
    assert!(r.sensors[0].gaps.is_empty());
}

fn rotation_chain(rot: KeyRotation) -> Vec<Event> {
    let mut specs = standard_events();
    specs[5] = (Kind::SensorKeyRotated, rot.to_data());
    build_chain("s1", specs)
}

#[test]
fn invalid_rotations() {
    let sensor_id = sensor("s1");
    // Bad signature.
    let mut rot = KeyRotation::sign(&sensor_id, &key("s1"), pk("s1-next"));
    rot.sig_by_old = SignatureBytes([7; 64]);
    let ev = rotation_chain(rot);
    let r = run(&standard_lines(&ev, "s1"), None);
    assert!(codes(&r).contains(&FindingCode::InvalidKeyRotation));

    // Signed by a key that is not in force (attacker rotates to its own key).
    let rot = KeyRotation::sign(&sensor_id, &key("attacker"), pk("s1-next"));
    let ev = rotation_chain(rot);
    let mut lines = standard_lines(&ev, "s1");
    lines[11] = L::C(checkpoint_at(&ev, 9, "s1-next"));
    let r = run(&lines, None);
    assert!(
        codes(&r).contains(&FindingCode::InvalidKeyRotation),
        "{:?}",
        r.findings
    );
    assert_eq!(r.status, Status::Tampered);

    // Missing payload.
    let mut specs = standard_events();
    specs[5] = (Kind::SensorKeyRotated, obj(json!({"old_key": "x"})));
    let ev = build_chain("s1", specs);
    let r = run(&standard_lines(&ev, "s1"), None);
    assert!(codes(&r).contains(&FindingCode::InvalidKeyRotation));
}

#[test]
fn rotation_before_any_checkpoint_needs_a_registered_old_key() {
    let sensor_id = sensor("s1");
    let rot = KeyRotation::sign(&sensor_id, &key("attacker"), pk("s1-next"));
    let ev = rotation_chain(rot);
    let mut lines = ev_lines(&ev);
    lines.push(L::C(checkpoint_at(&ev, 9, "s1-next")));
    // Without pinned keys the export is self-consistent.
    assert_eq!(run(&lines, None).status, Status::Intact);
    // With pinned keys the attacker's old key is rejected, and so is the new key.
    let r = run(&lines, Some(keys_file()));
    assert!(
        codes(&r).contains(&FindingCode::UntrustedKey),
        "{:?}",
        r.findings
    );
    assert_eq!(r.status, Status::Tampered);

    // The legitimate rotation is accepted before any checkpoint.
    let rot = KeyRotation::sign(&sensor_id, &key("s1"), pk("s1-next"));
    let ev = rotation_chain(rot);
    let mut lines = ev_lines(&ev);
    lines.push(L::C(checkpoint_at(&ev, 9, "s1-next")));
    let r = run(&lines, Some(keys_file()));
    assert_eq!(r.status, Status::Intact, "{:?}", r.findings);
    assert_eq!(r.sensors[0].keys.len(), 2);
}

#[test]
fn checkpoint_with_weak_key_is_rejected() {
    let ev = s1();
    let mut cp = checkpoint_at(&ev, 9, "s1");
    let mut id = [0u8; 32];
    id[0] = 1;
    cp.key = PublicKey(id);
    let mut lines = standard_lines(&ev, "s1");
    lines[11] = L::C(cp);
    let r = run(&lines, None);
    assert!(codes(&r).contains(&FindingCode::BadSignature));
    assert!(r.findings[0].message.contains("not a valid Ed25519"));
}

#[test]
fn only_checkpoints() {
    let ev = s1();
    let r = run(&[L::C(checkpoint_at(&ev, 4, "s1"))], Some(keys_file()));
    assert_eq!(
        codes(&r),
        vec![FindingCode::MissingSignedEvents, FindingCode::NoEvents]
    );
    assert_eq!(r.status, Status::Incomplete);
    let r = run(
        &[L::C(checkpoint_at(&ev, 4, "attacker"))],
        Some(keys_file()),
    );
    assert!(codes(&r).contains(&FindingCode::UntrustedKey));
}

#[test]
fn checkpoint_ahead_of_its_event_is_checked_when_the_event_arrives() {
    let ev = s1();
    // cp9 placed before e8, e9.
    let mut lines = ev_lines(&ev[..8]);
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    lines.extend(ev_lines(&ev[8..]));
    let r = run(&lines, Some(keys_file()));
    assert_eq!(r.status, Status::Intact, "{:?}", r.findings);

    let mut bad = ev.clone();
    bad[9].data.insert("code".into(), json!(3));
    let mut lines = ev_lines(&ev[..8]);
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    lines.extend(ev_lines(&bad[8..]));
    let r = run(&lines, None);
    assert!(codes(&r).contains(&FindingCode::HeadMismatch));

    let mut lines = ev_lines(&ev[..8]);
    lines.push(L::C(checkpoint_at(&ev, 9, "attacker")));
    lines.extend(ev_lines(&ev[8..]));
    let r = run(&lines, Some(keys_file()));
    assert!(codes(&r).contains(&FindingCode::UntrustedKey));
}

#[test]
fn late_checkpoint_of_a_previous_segment_cannot_be_checked() {
    let ev = s1();
    let mut lines = ev_lines(&ev[..3]);
    lines.push(L::C(checkpoint_at(&ev, 5, "s1")));
    lines.extend(ev_lines(&ev[6..]));
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    lines.push(L::C(checkpoint_at(&ev, 2, "s1")));
    let r = run(&lines, None);
    assert!(
        codes(&r).contains(&FindingCode::CheckpointRollback),
        "{:?}",
        r.findings
    );

    // Events 0..2, hole, events 6..9 without anchor, then a checkpoint at 2.
    let mut lines = ev_lines(&ev[..3]);
    lines.extend(ev_lines(&ev[6..]));
    lines.push(L::C(checkpoint_at(&ev, 2, "s1")));
    let r = run(&lines, None);
    assert!(
        codes(&r).contains(&FindingCode::LimitReached),
        "{:?}",
        r.findings
    );
}

#[test]
fn pending_checkpoints_are_bounded() {
    let ev = s1();
    let e = &ev[0];
    let mut lines = Vec::new();
    for s in 0..=(MAX_PENDING_CHECKPOINTS as u64 + 1) {
        lines.push(L::C(
            Checkpoint::sign(e.sensor, 100 + s, Hash256([1; 32]), time(0), &key("s1")).unwrap(),
        ));
    }
    let r = run(&lines, None);
    assert!(codes(&r).contains(&FindingCode::LimitReached));
}

#[test]
fn too_many_sensors_is_an_input_error() {
    let base = s1()[0].clone();
    let mut text = String::new();
    for i in 0..=MAX_SENSORS as u64 {
        let mut e = base.clone();
        e.sensor = Uuid7::from_parts(i, [0; 10]);
        text.push_str(&String::from_utf8(e.to_jcs()).unwrap());
        text.push('\n');
    }
    let err = verify_export(text.as_bytes(), VerifyOptions::default()).unwrap_err();
    assert!(matches!(err, VerifyError::TooManySensors));
    assert!(err.to_string().contains("sensors"));
}

#[test]
fn findings_are_capped_but_counted() {
    let mut text = String::new();
    for _ in 0..20 {
        text.push_str("{}\n");
    }
    let r = verify_export(
        text.as_bytes(),
        VerifyOptions {
            trusted_keys: None,
            max_findings: 5,
            receipts: None,
        },
    )
    .unwrap();
    assert_eq!(r.findings.len(), 5);
    assert_eq!(r.findings_omitted, 16); // 20 malformed + no_events − 5 listed
    assert_eq!(r.tampered_findings, 20);
}

#[test]
fn blank_lines_and_crlf_are_ignored() {
    let text = export(&standard_lines(&s1(), "s1")).replace('\n', "\r\n\r\n  \n");
    let r = verify_export(text.as_bytes(), VerifyOptions::default()).unwrap();
    assert_eq!(r.status, Status::Intact, "{:?}", r.findings);
    assert_eq!(r.lines, 36);
}

struct Broken;
impl std::io::Read for Broken {
    fn read(&mut self, _: &mut [u8]) -> std::io::Result<usize> {
        Err(std::io::Error::other("disk on fire"))
    }
}

#[test]
fn io_errors_are_reported() {
    let err = verify_reader(std::io::BufReader::new(Broken), VerifyOptions::default()).unwrap_err();
    assert!(matches!(err, VerifyError::Io(_)));
}

#[test]
fn keys_file_parsing() {
    let k = keys_file();
    let back = TrustedKeys::from_json(k.to_json().as_bytes()).unwrap();
    assert_eq!(back, k);
    assert!(back.contains(&sensor("s1"), &pk("s1")));
    assert!(!back.contains(&sensor("s1"), &pk("s2")));
    for bad in [
        "[]",
        "{}",
        r#"{"sensors": [], "x": 1}"#,
        r#"{"sensors": {}, "x": 1}"#,
        r#"{"sensors": {"x": []}}"#,
        r#"{"sensors": {"01a2514e-f9e0-704c-ab7d-180c186fef05": "k"}}"#,
        r#"{"sensors": {"01a2514e-f9e0-704c-ab7d-180c186fef05": [1]}}"#,
        r#"{"sensors": {"01a2514e-f9e0-704c-ab7d-180c186fef05": ["AAAA"]}}"#,
        r#"{"sensors": {"01a2514e-f9e0-704c-ab7d-180c186fef05": ["AQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"]}}"#,
    ] {
        assert!(TrustedKeys::from_json(bad.as_bytes()).is_err(), "{bad}");
    }
}

#[test]
fn keys_file_versions() {
    let s1 = sensor("s1");
    let key = pk("s1").to_b64();
    // Version 1: every key valid everywhere, marked legacy.
    let v1 = TrustedKeys::from_json(format!(r#"{{"sensors": {{"{s1}": ["{key}"]}}}}"#).as_bytes())
        .unwrap();
    assert!(v1.is_legacy());
    assert!(v1.allows(&s1, &pk("s1"), 1 << 40));
    // Version 2: periods, inclusive.
    let v2 = TrustedKeys::from_json(
        format!(r#"{{"v": 2, "sensors": {{"{s1}": [{{"key": "{key}", "from_seq": 3, "until_seq": 7}}]}}}}"#)
            .as_bytes(),
    )
    .unwrap();
    assert!(!v2.is_legacy());
    assert!(!v2.allows(&s1, &pk("s1"), 2));
    assert!(v2.allows(&s1, &pk("s1"), 3) && v2.allows(&s1, &pk("s1"), 7));
    assert!(!v2.allows(&s1, &pk("s1"), 8));
    assert_eq!(TrustedKeys::from_json(v2.to_json().as_bytes()).unwrap(), v2);
    for bad in [
        r#"{"v": 3, "sensors": {}}"#.to_string(),
        format!(r#"{{"v": 2, "sensors": {{"{s1}": ["{key}"]}}}}"#),
        format!(r#"{{"v": 2, "sensors": {{"{s1}": [{{"key": "{key}"}}]}}}}"#),
        format!(
            r#"{{"v": 2, "sensors": {{"{s1}": [{{"key": "{key}", "from_seq": 5, "until_seq": 4}}]}}}}"#
        ),
        format!(
            r#"{{"v": 2, "sensors": {{"{s1}": [{{"key": "{key}", "from_seq": 0, "until_seq": null, "x": 1}}]}}}}"#
        ),
        format!(
            r#"{{"v": 2, "sensors": {{"{s1}": [{{"key": "{key}", "from_seq": -1, "until_seq": null}}]}}}}"#
        ),
        format!(
            r#"{{"sensors": {{"{s1}": [{{"key": "{key}", "from_seq": 0, "until_seq": null}}]}}}}"#
        ),
    ] {
        assert!(TrustedKeys::from_json(bad.as_bytes()).is_err(), "{bad}");
    }
}

#[test]
fn legacy_keys_file_is_marked_in_the_report() {
    let bytes = std::fs::read(
        std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../vectors/valid-chain.jsonl"),
    )
    .unwrap();
    let s1 = sensor("s1");
    let v1 = TrustedKeys::from_json(
        format!(r#"{{"sensors": {{"{s1}": ["{}"]}}}}"#, pk("s1").to_b64()).as_bytes(),
    )
    .unwrap();
    let r = verify_export(
        &bytes,
        VerifyOptions {
            trusted_keys: Some(v1),
            ..VerifyOptions::default()
        },
    )
    .unwrap();
    assert_eq!(r.status, Status::Intact);
    assert_eq!(r.key_source, "pinned_legacy");
}

#[test]
fn rotated_key_carries_over_a_declared_gap() {
    // Rotation at seq 3, events 5..6 lost and declared at seq 8, checkpoint at
    // 9 signed by the new key, which is not in keys.json.
    let sensor_id = sensor("s1");
    let mut specs = standard_events();
    specs[3] = (
        Kind::SensorKeyRotated,
        KeyRotation::sign(&sensor_id, &key("s1"), pk("s1-next")).to_data(),
    );
    specs[8] = (
        Kind::SensorGap,
        obj(json!({"from_seq": 5, "to_seq": 6, "reason": "crash"})),
    );
    let ev = build_chain("s1", specs);
    let mut lines = ev_lines(&ev[..3]);
    lines.push(L::C(checkpoint_at(&ev, 2, "s1")));
    lines.extend(ev_lines(&ev[3..5]));
    lines.push(L::C(checkpoint_at(&ev, 4, "s1-next")));
    lines.extend(ev_lines(&ev[7..]));
    lines.push(L::C(checkpoint_at(&ev, 9, "s1-next")));
    let r = run(&lines, Some(keys_file()));
    assert_eq!(
        codes(&r),
        vec![FindingCode::DeclaredGap],
        "{:?}",
        r.findings
    );

    // A retired key cannot sign after the gap.
    let n = lines.len();
    lines[n - 1] = L::C(checkpoint_at(&ev, 9, "s1"));
    let r = run(&lines, Some(keys_file()));
    assert_eq!(r.status, Status::Tampered, "{:?}", r.findings);
}

fn receipts(lines: &[(u64, u64, Hash256, &str)]) -> undenia_format::Receipts {
    let mut file = Vec::new();
    for (last, cp, head, k) in lines {
        let r = undenia_format::Receipt::sign(sensor("s1"), *last, *cp, *head, time(500), &key(k))
            .unwrap();
        file.extend(r.to_jcs());
        file.push(b'\n');
    }
    undenia_format::Receipts::from_jsonl(&file, pk("platform")).unwrap()
}

fn run_receipts(lines: &[L], r: undenia_format::Receipts) -> Report {
    verify_export(
        export(lines).as_bytes(),
        VerifyOptions {
            receipts: Some(r),
            ..VerifyOptions::default()
        },
    )
    .unwrap()
}

#[test]
fn receipts_reveal_cuts_mismatches_and_bad_receipts() {
    let ev = s1();
    let lines = standard_lines(&ev, "s1");
    let h9 = ev[9].entry_hash();
    // Matching receipt: intact.
    let r = run_receipts(&lines, receipts(&[(9, 9, h9, "platform")]));
    assert_eq!(r.status, Status::Intact, "{:?}", r.findings);
    // Export cut at the checkpoint at seq 4.
    let r = run_receipts(&lines[..6], receipts(&[(9, 9, h9, "platform")]));
    assert_eq!(codes(&r), vec![FindingCode::ShorterThanReceipt]);
    // Another event at seq 9 than the one stored.
    let r = run_receipts(&lines, receipts(&[(9, 9, Hash256([1; 32]), "platform")]));
    assert_eq!(codes(&r), vec![FindingCode::ReceiptMismatch]);
    // The last checkpoint was removed.
    let r = run_receipts(&lines[..11], receipts(&[(9, 9, h9, "platform")]));
    assert_eq!(r.status, Status::Tampered);
    assert!(codes(&r).contains(&FindingCode::ShorterThanReceipt));
    // A receipt signed by another key is reported, not trusted.
    let r = run_receipts(&lines, receipts(&[(9, 9, h9, "attacker")]));
    assert_eq!(codes(&r), vec![FindingCode::BadReceipt]);
    // A receipt for a sensor absent from the export.
    let e2 = s2();
    let other: Vec<L> = e2
        .iter()
        .map(|e| L::E(e.clone()))
        .chain(std::iter::once(L::C(checkpoint_at(&e2, 4, "s2"))))
        .collect();
    let r = run_receipts(&other, receipts(&[(9, 9, h9, "platform")]));
    assert_eq!(codes(&r), vec![FindingCode::ShorterThanReceipt]);
    // An export longer than an older receipt is fine.
    let r = run_receipts(&lines, receipts(&[(4, 4, ev[4].entry_hash(), "platform")]));
    assert_eq!(r.status, Status::Intact);
}
