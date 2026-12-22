// SPDX-License-Identifier: Apache-2.0

//! Checks the committed test vectors in `spec/vectors/`:
//! they must match the deterministic generator byte for byte, and every
//! export must verify to the expected result.
//!
//! Regenerate with:
//! `cargo test -p undenia-format --test vectors -- --ignored write_vectors`

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::collections::BTreeSet;
use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::*;
use undenia_format::merkle::{self, InclusionProof};
use undenia_format::{
    csr_pem_to_der, csr_spki_sha256, enroll_proof_message, jcs, json::parse_strict,
    sign_enroll_proof, verify_enroll_proof, verify_export, Line, PublicKey, Report, SignatureBytes,
    Status, TrustedKeys, Uuid7, VerifyOptions,
};

fn dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../vectors")
}

struct Expect {
    file: &'static str,
    without_keys: (Status, &'static [&'static str]),
    with_keys: (Status, &'static [&'static str]),
    first_tampered_line: Option<u64>,
}

use Status::{Incomplete as I, Intact as OK, Tampered as T};

fn expectations() -> Vec<Expect> {
    let e = |file, wo, wk, line| Expect {
        file,
        without_keys: wo,
        with_keys: wk,
        first_tampered_line: line,
    };
    vec![
        e("valid-chain.jsonl", (OK, &[]), (OK, &[]), None),
        e("valid-two-sensors.jsonl", (OK, &[]), (OK, &[]), None),
        e("valid-jcs-edge-cases.jsonl", (OK, &[]), (OK, &[]), None),
        e("valid-segment.jsonl", (OK, &[]), (OK, &[]), None),
        e("valid-key-rotation.jsonl", (OK, &[]), (OK, &[]), None),
        e(
            "tampered-modified.jsonl",
            (T, &["chain_broken"]),
            (T, &["chain_broken"]),
            Some(5),
        ),
        e(
            "tampered-modified-last.jsonl",
            (T, &["head_mismatch", "unsigned_events"]),
            (T, &["head_mismatch", "unsigned_events"]),
            Some(12),
        ),
        e(
            "tampered-deleted.jsonl",
            (T, &["undeclared_gap", "unsigned_events"]),
            (T, &["undeclared_gap", "unsigned_events"]),
            Some(8),
        ),
        e(
            "tampered-inserted.jsonl",
            (T, &["chain_broken", "out_of_order"]),
            (T, &["chain_broken", "out_of_order"]),
            Some(9),
        ),
        e(
            "tampered-reordered.jsonl",
            (T, &["out_of_order", "undeclared_gap", "unsigned_events"]),
            (T, &["out_of_order", "undeclared_gap", "unsigned_events"]),
            Some(8),
        ),
        e(
            "tampered-bad-signature.jsonl",
            (T, &["bad_signature", "unsigned_events"]),
            (T, &["bad_signature", "unsigned_events"]),
            Some(12),
        ),
        e(
            "tampered-fork.jsonl",
            (T, &["fork"]),
            (T, &["fork"]),
            Some(13),
        ),
        e(
            "tampered-rollback.jsonl",
            (T, &["checkpoint_rollback"]),
            (T, &["checkpoint_rollback"]),
            Some(13),
        ),
        e(
            "tampered-unanchored-segment.jsonl",
            (T, &["undeclared_gap"]),
            (T, &["undeclared_gap"]),
            Some(1),
        ),
        e(
            "tampered-untrusted-key.jsonl",
            (OK, &[]),
            (T, &["unsigned_events", "untrusted_key"]),
            None,
        ),
        e(
            "tampered-key-mismatch.jsonl",
            (T, &["key_mismatch", "unsigned_events"]),
            (T, &["key_mismatch", "unsigned_events"]),
            Some(12),
        ),
        e(
            "tampered-malformed-line.jsonl",
            (T, &["malformed_line", "undeclared_gap", "unsigned_events"]),
            (T, &["malformed_line", "undeclared_gap", "unsigned_events"]),
            Some(3),
        ),
        e(
            "incomplete-unsigned-tail.jsonl",
            (I, &["unsigned_events"]),
            (I, &["unsigned_events"]),
            None,
        ),
        e(
            "incomplete-sensor-gap.jsonl",
            (I, &["declared_gap"]),
            (I, &["declared_gap"]),
            None,
        ),
        e(
            "tampered-anchored-gap.jsonl",
            (T, &["unexplained_deletion"]),
            (T, &["unexplained_deletion"]),
            Some(8),
        ),
        e(
            "incomplete-truncated.jsonl",
            (I, &["missing_signed_events", "unsigned_events"]),
            (I, &["missing_signed_events", "unsigned_events"]),
            None,
        ),
        e(
            "valid-retired-key-rotation.jsonl",
            (OK, &[]),
            (OK, &[]),
            None,
        ),
        e(
            "tampered-retired-key.jsonl",
            (OK, &[]),
            (T, &["retired_key", "unsigned_events"]),
            None,
        ),
        e(
            "tampered-retired-key-after-rotation.jsonl",
            (
                T,
                &["key_mismatch", "unexplained_deletion", "unsigned_events"],
            ),
            (
                T,
                &["retired_key", "unexplained_deletion", "unsigned_events"],
            ),
            Some(11),
        ),
        e(
            "valid-best-effort-capture.jsonl",
            (OK, &["best_effort_capture"]),
            (OK, &["best_effort_capture"]),
            None,
        ),
    ]
}

fn codes(r: &Report) -> Vec<String> {
    let set: BTreeSet<String> = r
        .findings
        .iter()
        .map(|f| {
            serde_json::to_value(f.code)
                .unwrap()
                .as_str()
                .unwrap()
                .to_owned()
        })
        .collect();
    set.into_iter().collect()
}

fn status_str(s: Status) -> &'static str {
    match s {
        Status::Intact => "intact",
        Status::Incomplete => "incomplete",
        Status::Tampered => "tampered",
    }
}

fn exit(s: Status) -> i32 {
    match s {
        Status::Intact => 0,
        Status::Incomplete => 1,
        Status::Tampered => 2,
    }
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn pretty(v: &Value) -> String {
    let mut s = serde_json::to_string_pretty(v).unwrap();
    s.push('\n');
    s
}

/// Every generated file: (relative path, content).
fn generated() -> Vec<(String, String)> {
    let mut files = Vec::new();
    let vecs = vectors();
    let exp = expectations();
    assert_eq!(vecs.len(), exp.len());
    let mut expected = Vec::new();
    for (v, e) in vecs.iter().zip(&exp) {
        assert_eq!(v.name, e.file);
        files.push((v.name.to_owned(), v.content.clone()));
        let mode = |(s, c): (Status, &[&str])| json!({"status": status_str(s), "exit_code": exit(s), "codes": c});
        expected.push(json!({
            "file": v.name,
            "description": v.description,
            "without_keys": mode(e.without_keys),
            "with_keys": mode(e.with_keys),
            "first_tampered_line": e.first_tampered_line,
        }));
    }
    files.push((
        "expected.json".into(),
        pretty(&json!({
            "about": "Expected verification result of each export. 'with_keys' uses keys.json. 'codes' is the sorted set of finding codes.",
            "seed": SEED,
            "vectors": expected,
        })),
    ));
    let keys: Value = serde_json::from_str(&keys_file().to_json()).unwrap();
    files.push(("keys.json".into(), pretty(&keys)));
    // Enrolment proof of possession (SPEC §9).
    let spki = csr_spki_sha256(&csr_pem_to_der(ENROLL_CSR_PEM).unwrap()).unwrap();
    let msg = enroll_proof_message(ENROLL_TOKEN, &sensor("s1"), &spki);
    let proof = sign_enroll_proof(&key("s1"), ENROLL_TOKEN, &sensor("s1"), &spki).unwrap();
    files.push((
        "enroll-proof.json".into(),
        pretty(&json!({
            "about": "Enrolment proof (SPEC §9): Ed25519 signature by the sensor signing key of \"undenia/v1/enroll-proof\" || 0x00 || SHA-256(token UTF-8) || sensor id (16 bytes, RFC 9562 order) || SHA-256(SubjectPublicKeyInfo DER of the CSR). The signing key is s1 (see README); the TLS key of the CSR derives from the seed with label key/tls.",
            "token": ENROLL_TOKEN,
            "token_sha256_hex": hex(&msg[24..56]),
            "sensor_id": sensor("s1").to_string(),
            "sensor_id_bytes_hex": hex(sensor("s1").as_bytes()),
            "signing_key": pk("s1").to_b64(),
            "csr_pem": ENROLL_CSR_PEM,
            "csr_spki_sha256_hex": hex(&spki),
            "message_hex": hex(&msg),
            "proof": proof.to_b64(),
        })),
    ));

    // Platform receipts for valid-chain.jsonl (sensor s1 stored up to seq 9).
    files.push(("receipts.jsonl".into(), receipts_file()));
    files.push((
        "platform-key.txt".into(),
        format!("{}\n", pk("platform").to_b64()),
    ));

    // Per-line canonical forms and hashes.
    let mut hashes = Vec::new();
    for v in vecs
        .iter()
        .filter(|v| v.name == "valid-chain.jsonl" || v.name == "valid-jcs-edge-cases.jsonl")
    {
        for (i, l) in v.content.lines().enumerate() {
            match Line::parse(l.as_bytes()).unwrap() {
                Line::Event(e) => hashes.push(json!({
                    "file": v.name,
                    "line": i + 1,
                    "type": "event",
                    "seq": e.seq,
                    "jcs": String::from_utf8(e.to_jcs()).unwrap(),
                    "entry_hash": e.entry_hash().to_b64(),
                    "entry_hash_hex": e.entry_hash().to_hex(),
                })),
                Line::Checkpoint(c) => hashes.push(json!({
                    "file": v.name,
                    "line": i + 1,
                    "type": "checkpoint",
                    "seq": c.seq,
                    "signed_jcs": jcs::to_string(&c.unsigned_value()),
                    "sig": c.sig.to_b64(),
                    "anchor_leaf_hex": c.anchor_leaf().to_hex(),
                })),
            }
        }
    }
    files.push((
        "hashes.json".into(),
        pretty(&json!({
            "about": "entry_hash = SHA-256(\"undenia/v1/entry\" || 0x00 || jcs). Checkpoint signatures are Ed25519 over \"undenia/v1/checkpoint\" || 0x00 || signed_jcs. anchor_leaf = SHA-256(\"undenia/v1/anchor-leaf\" || 0x00 || JCS(checkpoint with sig)).",
            "lines": hashes,
        })),
    ));

    // Merkle: anchoring tree over the checkpoints of valid-chain and valid-jcs-edge-cases.
    let mut cps = Vec::new();
    for v in vecs
        .iter()
        .filter(|v| v.name == "valid-chain.jsonl" || v.name == "valid-jcs-edge-cases.jsonl")
    {
        for l in v.content.lines() {
            if let Line::Checkpoint(c) = Line::parse(l.as_bytes()).unwrap() {
                cps.push(c);
            }
        }
    }
    let leaves: Vec<String> = cps.iter().map(|c| c.anchor_leaf().to_hex()).collect();
    let proofs: Vec<Value> = (0..cps.len())
        .map(|i| serde_json::to_value(InclusionProof::for_checkpoint(&cps, i).unwrap()).unwrap())
        .collect();
    let rfc_leaves: Vec<Vec<u8>> = vec![
        vec![],
        vec![0x00],
        vec![0x10],
        vec![0x20, 0x21],
        vec![0x30, 0x31],
        vec![0x40, 0x41, 0x42, 0x43],
        vec![0x50, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57],
        (0x60u8..=0x6f).collect(),
    ];
    let rfc_roots: Vec<String> = (1..=rfc_leaves.len())
        .map(|n| merkle::root(&rfc_leaves[..n]).to_hex())
        .collect();
    files.push((
        "merkle.json".into(),
        pretty(&json!({
            "about": "RFC 6962 trees. 'anchor' uses the anchor_leaf of the checkpoints of valid-chain.jsonl then valid-jcs-edge-cases.jsonl, in that order, as leaf inputs; proofs and root are base64url. 'rfc6962' gives the reference roots (hex) of the first n leaves (hex inputs).",
            "anchor": {
                "leaves_hex": leaves,
                "root": merkle::anchor_root(&cps).to_b64(),
                "proofs": proofs,
            },
            "rfc6962": {
                "leaves_hex": rfc_leaves.iter().map(|l| l.iter().map(|b| format!("{b:02x}")).collect::<String>()).collect::<Vec<_>>(),
                "roots_hex": rfc_roots,
                "empty_root_hex": merkle::root::<Vec<u8>>(&[]).to_hex(),
            },
        })),
    ));

    let invalid: Vec<Value> = invalid_lines()
        .into_iter()
        .map(|(name, line)| json!({"name": name, "line": line}))
        .collect();
    files.push((
        "invalid-lines.json".into(),
        pretty(&json!({
            "about": "Each line MUST be rejected by a conforming parser.",
            "lines": invalid,
        })),
    ));

    let cases: Vec<Value> = jcs_cases()
        .into_iter()
        .map(|(name, input, out)| json!({"name": name, "input": input, "canonical": out}))
        .collect();
    files.push((
        "jcs-cases.json".into(),
        pretty(&json!({
            "about": "RFC 8785 canonicalization of inputs that are valid in the evidence format. See also jcs/rfc8785 for the upstream test suite.",
            "cases": cases,
        })),
    ));
    files
}

#[test]
#[ignore = "writes spec/vectors; run explicitly to regenerate"]
fn write_vectors() {
    for (name, content) in generated() {
        fs::write(dir().join(name), content).unwrap();
    }
}

#[test]
fn vectors_are_up_to_date() {
    for (name, content) in generated() {
        let on_disk = fs::read_to_string(dir().join(&name))
            .unwrap_or_else(|e| panic!("{name}: {e} (run the write_vectors test)"));
        assert!(
            on_disk == content,
            "{name} differs from the generator; run write_vectors"
        );
    }
}

#[test]
fn every_vector_verifies_as_expected() {
    let keys = TrustedKeys::from_json(&fs::read(dir().join("keys.json")).unwrap()).unwrap();
    for e in expectations() {
        let bytes = fs::read(dir().join(e.file)).unwrap();
        for (mode, opts, (status, want)) in [
            ("without keys", VerifyOptions::default(), e.without_keys),
            (
                "with keys",
                VerifyOptions {
                    trusted_keys: Some(keys.clone()),
                    ..VerifyOptions::default()
                },
                e.with_keys,
            ),
        ] {
            let r = verify_export(&bytes, opts).unwrap();
            assert_eq!(r.status, status, "{} {mode}: {:#?}", e.file, r.findings);
            assert_eq!(codes(&r), want, "{} {mode}: {:#?}", e.file, r.findings);
            if mode == "without keys" {
                assert_eq!(
                    r.first_tampered().and_then(|f| f.line),
                    e.first_tampered_line,
                    "{}",
                    e.file
                );
            }
        }
    }
}

#[test]
fn invalid_lines_are_rejected() {
    let doc: Value =
        serde_json::from_slice(&fs::read(dir().join("invalid-lines.json")).unwrap()).unwrap();
    for item in doc["lines"].as_array().unwrap() {
        let line = item["line"].as_str().unwrap();
        assert!(
            Line::parse(line.as_bytes()).is_err(),
            "accepted: {}",
            item["name"]
        );
    }
}

#[test]
fn hashes_match() {
    let doc: Value = serde_json::from_slice(&fs::read(dir().join("hashes.json")).unwrap()).unwrap();
    for item in doc["lines"].as_array().unwrap() {
        if item["type"] == "event" {
            let jcs_text = item["jcs"].as_str().unwrap();
            let e = Line::parse(jcs_text.as_bytes()).unwrap();
            let Line::Event(e) = e else { panic!() };
            assert_eq!(
                e.entry_hash().to_b64(),
                item["entry_hash"].as_str().unwrap()
            );
            assert_eq!(e.to_jcs(), jcs_text.as_bytes());
        }
    }
}

#[test]
fn jcs_cases_match() {
    let doc: Value =
        serde_json::from_slice(&fs::read(dir().join("jcs-cases.json")).unwrap()).unwrap();
    for c in doc["cases"].as_array().unwrap() {
        let v = parse_strict(c["input"].as_str().unwrap().as_bytes()).unwrap();
        assert_eq!(
            jcs::to_string(&v),
            c["canonical"].as_str().unwrap(),
            "{}",
            c["name"]
        );
    }
}

#[test]
fn rfc8785_upstream_suite() {
    let base = dir().join("jcs/rfc8785");
    let mut n = 0;
    for entry in fs::read_dir(base.join("input")).unwrap() {
        let path = entry.unwrap().path();
        let name = path.file_name().unwrap().to_owned();
        let input = fs::read(&path).unwrap();
        let expected = fs::read(base.join("output").join(&name)).unwrap();
        // The upstream suite uses non-integer numbers: parse with serde_json
        // (float_roundtrip), not with the strict evidence parser.
        let v: Value = serde_json::from_slice(&input).unwrap();
        assert_eq!(
            String::from_utf8(jcs::to_vec(&v)).unwrap(),
            String::from_utf8(expected).unwrap().trim_end_matches('\n'),
            "{name:?}"
        );
        n += 1;
    }
    assert!(n >= 6);
}

#[test]
fn rfc8785_appendix_b_numbers() {
    let doc: Value =
        serde_json::from_slice(&fs::read(dir().join("jcs/numbers.json")).unwrap()).unwrap();
    for c in doc["cases"].as_array().unwrap() {
        let bits = u64::from_str_radix(c["ieee754_hex"].as_str().unwrap(), 16).unwrap();
        let f = f64::from_bits(bits);
        let v = json!(f);
        assert_eq!(
            jcs::to_string(&v),
            c["canonical"].as_str().unwrap(),
            "{bits:016x}"
        );
    }
}

#[test]
fn best_effort_events_are_counted_and_informative() {
    let bytes = fs::read(dir().join("valid-best-effort-capture.jsonl")).unwrap();
    let r = verify_export(&bytes, VerifyOptions::default()).unwrap();
    assert_eq!(r.status, Status::Intact);
    assert_eq!(r.exit_code(), 0);
    assert_eq!(r.tampered_findings, 0);
    assert_eq!(r.incomplete_findings, 0);
    assert_eq!(r.sensors.len(), 1);
    assert_eq!(r.sensors[0].best_effort_events, 4);
    let f = &r.findings[0];
    assert_eq!(f.severity, undenia_format::Severity::Info);
    assert_eq!(f.seq, Some(0));
    assert_eq!(f.line, Some(1));
    let v = serde_json::to_value(&r).unwrap();
    assert_eq!(v["findings"][0]["severity"], "info");
    assert_eq!(v["sensors"][0]["best_effort_events"], 4);
    // The reference chain has none.
    let plain = fs::read(dir().join("valid-chain.jsonl")).unwrap();
    let r = verify_export(&plain, VerifyOptions::default()).unwrap();
    assert_eq!(r.sensors[0].best_effort_events, 0);
}

#[test]
fn receipts_detect_a_cut_export() {
    let platform = undenia_format::Receipts::from_jsonl(
        &fs::read(dir().join("receipts.jsonl")).unwrap(),
        pk("platform"),
    )
    .unwrap();
    let full = fs::read(dir().join("valid-chain.jsonl")).unwrap();
    let opts = || VerifyOptions {
        receipts: Some(platform.clone()),
        ..VerifyOptions::default()
    };
    assert_eq!(verify_export(&full, opts()).unwrap().status, Status::Intact);
    // Cut at the checkpoint at seq 4: intact on its own, tampered with the receipt.
    let text = String::from_utf8(full).unwrap();
    let cut: String = text.lines().take(6).map(|l| format!("{l}\n")).collect();
    assert_eq!(
        verify_export(cut.as_bytes(), VerifyOptions::default())
            .unwrap()
            .status,
        Status::Intact
    );
    let r = verify_export(cut.as_bytes(), opts()).unwrap();
    assert_eq!(r.status, Status::Tampered);
    assert_eq!(codes(&r), vec!["shorter_than_receipt"]);
}

#[test]
fn enroll_proof_vector() {
    let v: Value =
        serde_json::from_slice(&fs::read(dir().join("enroll-proof.json")).unwrap()).unwrap();
    let s = |k: &str| v[k].as_str().unwrap().to_owned();
    let spki = csr_spki_sha256(&csr_pem_to_der(&s("csr_pem")).unwrap()).unwrap();
    assert_eq!(hex(&spki), s("csr_spki_sha256_hex"));
    let sensor_id = Uuid7::parse(&s("sensor_id"), "sensor_id").unwrap();
    assert_eq!(hex(sensor_id.as_bytes()), s("sensor_id_bytes_hex"));
    let msg = enroll_proof_message(&s("token"), &sensor_id, &spki);
    assert_eq!(msg.len(), 104);
    assert_eq!(hex(&msg), s("message_hex"));
    let key = PublicKey::from_b64(&s("signing_key")).unwrap();
    let proof = SignatureBytes::from_b64(&s("proof")).unwrap();
    verify_enroll_proof(&key, &s("token"), &sensor_id, &spki, &proof).unwrap();
    assert!(verify_enroll_proof(&key, "und_enr_other", &sensor_id, &spki, &proof).is_err());
}
