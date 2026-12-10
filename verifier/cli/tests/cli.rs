// SPDX-License-Identifier: Apache-2.0

//! End-to-end tests of the `undenia-verify` binary on the spec vectors.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::io::Write;
use std::path::PathBuf;
use std::process::{Command, Output, Stdio};

fn vectors() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../spec/vectors")
}

fn run(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_undenia-verify"))
        .args(args)
        .output()
        .unwrap()
}

fn path(name: &str) -> String {
    vectors().join(name).to_string_lossy().into_owned()
}

#[test]
fn exit_codes_match_expected_json() {
    let expected: serde_json::Value =
        serde_json::from_slice(&std::fs::read(vectors().join("expected.json")).unwrap()).unwrap();
    let keys = path("keys.json");
    for v in expected["vectors"].as_array().unwrap() {
        let file = path(v["file"].as_str().unwrap());
        let out = run(&[&file]);
        assert_eq!(
            i64::from(out.status.code().unwrap()),
            v["without_keys"]["exit_code"].as_i64().unwrap(),
            "{file}"
        );
        let out = run(&[&file, "--keys", &keys, "--json"]);
        assert_eq!(
            i64::from(out.status.code().unwrap()),
            v["with_keys"]["exit_code"].as_i64().unwrap(),
            "{file}"
        );
        let report: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
        assert_eq!(report["status"], v["with_keys"]["status"], "{file}");
        assert_eq!(report["key_source"], "pinned");
    }
}

#[test]
fn human_output() {
    let out = run(&[&path("tampered-deleted.jsonl")]);
    let text = String::from_utf8(out.stdout).unwrap();
    assert!(text.starts_with("TAMPERED"), "{text}");
    assert!(text.contains("line 8"), "{text}");
    assert!(text.contains("DELETED"), "{text}");
    assert!(text.contains("--keys"), "{text}");

    let out = run(&[&path("valid-segment.jsonl"), "--keys", &path("keys.json")]);
    let text = String::from_utf8(out.stdout).unwrap();
    assert!(text.starts_with("INTACT"), "{text}");
    assert!(text.contains("starts at:   seq 5"), "{text}");
    assert!(!text.contains("--keys"), "{text}");

    let out = run(&[&path("incomplete-sensor-gap.jsonl")]);
    let text = String::from_utf8(out.stdout).unwrap();
    assert!(text.starts_with("INCOMPLETE"), "{text}");
    assert!(text.contains("buffer_overflow"), "{text}");
    assert_eq!(out.status.code(), Some(1));

    let out = run(&[
        &path("incomplete-unsigned-tail.jsonl"),
        "--max-findings",
        "0",
    ]);
    let text = String::from_utf8(out.stdout).unwrap();
    assert!(text.contains("unsigned:    seq 5 to 9"), "{text}");

    let out = run(&[&path("valid-best-effort-capture.jsonl")]);
    let text = String::from_utf8(out.stdout).unwrap();
    assert!(text.starts_with("INTACT"), "{text}");
    assert!(text.contains("capture:     PARTIAL: 4 event(s)"), "{text}");
    assert!(
        text.contains("[info] line 1: best_effort_capture"),
        "{text}"
    );
    assert_eq!(out.status.code(), Some(0));
}

#[test]
fn reads_stdin() {
    let mut child = Command::new(env!("CARGO_BIN_EXE_undenia-verify"))
        .arg("-")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let data = std::fs::read(vectors().join("valid-chain.jsonl")).unwrap();
    child.stdin.take().unwrap().write_all(&data).unwrap();
    let out = child.wait_with_output().unwrap();
    assert_eq!(out.status.code(), Some(0));
}

#[test]
fn input_errors_exit_3() {
    let dir = std::env::temp_dir().join(format!("undenia-cli-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let empty = dir.join("empty.jsonl");
    std::fs::write(&empty, "\n\n").unwrap();
    let bad_keys = dir.join("keys.json");
    std::fs::write(&bad_keys, r#"{"sensors": {"not-a-uuid": []}}"#).unwrap();
    let big_keys = dir.join("big.json");
    std::fs::write(&big_keys, vec![b' '; (1 << 20) + 1]).unwrap();

    for args in [
        vec!["/definitely/not/here.jsonl".to_owned()],
        vec![empty.to_string_lossy().into_owned()],
        vec![dir.to_string_lossy().into_owned()],
        vec![
            path("valid-chain.jsonl"),
            "--keys".into(),
            bad_keys.to_string_lossy().into_owned(),
        ],
        vec![
            path("valid-chain.jsonl"),
            "--keys".into(),
            big_keys.to_string_lossy().into_owned(),
        ],
        vec![
            path("valid-chain.jsonl"),
            "--keys".into(),
            "/nope.json".into(),
        ],
        vec!["--unknown-flag".into()],
        vec![],
    ] {
        let a: Vec<&str> = args.iter().map(String::as_str).collect();
        let out = run(&a);
        assert_eq!(out.status.code(), Some(3), "{args:?}");
    }
    assert_eq!(run(&["--help"]).status.code(), Some(0));
    assert_eq!(run(&["--version"]).status.code(), Some(0));
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn oversized_line_is_tampered_not_loaded() {
    let dir = std::env::temp_dir().join(format!("undenia-cli-big-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let f = dir.join("big.jsonl");
    let mut data = std::fs::read(vectors().join("valid-chain.jsonl")).unwrap();
    data.extend(vec![b'x'; (1 << 20) + 10]);
    data.push(b'\n');
    std::fs::write(&f, data).unwrap();
    let out = run(&[f.to_str().unwrap(), "--json"]);
    assert_eq!(out.status.code(), Some(2));
    let report: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(report["findings"][0]["code"], "line_too_long");
    assert_eq!(report["findings"][0]["line"], 13);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn hostile_text_is_escaped() {
    let dir = std::env::temp_dir().join(format!("undenia-cli-esc-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let f = dir.join("esc.jsonl");
    std::fs::write(&f, "{\"\u{1b}[31mred\":1}\n").unwrap();
    let out = run(&[f.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(2));
    assert!(!out.stdout.contains(&0x1b));
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn receipts_reveal_a_cut_export() {
    let key = std::fs::read_to_string(vectors().join("platform-key.txt")).unwrap();
    let receipts = path("receipts.jsonl");
    let full = path("valid-chain.jsonl");
    let ok = run(&[&full, "--receipts", &receipts, "--platform-key", key.trim()]);
    assert_eq!(
        ok.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&ok.stdout)
    );
    // The same export cut at the checkpoint at seq 4 verifies on its own...
    let dir = tempfile_dir();
    let cut = dir.join("cut.jsonl");
    let text = std::fs::read_to_string(&full).unwrap();
    let head: String = text.lines().take(6).map(|l| format!("{l}\n")).collect();
    std::fs::write(&cut, head).unwrap();
    let cut = cut.to_string_lossy().into_owned();
    assert_eq!(run(&[&cut]).status.code(), Some(0));
    // ...but not against the platform receipt.
    let out = run(&[
        &cut,
        "--json",
        "--receipts",
        &receipts,
        "--platform-key",
        key.trim(),
    ]);
    assert_eq!(out.status.code(), Some(2));
    let report: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(report["findings"][0]["code"], "shorter_than_receipt");
    // Receipts need the platform key, and a wrong key is an input error.
    assert_eq!(
        run(&[&full, "--receipts", &receipts]).status.code(),
        Some(3)
    );
    assert_eq!(
        run(&[&full, "--receipts", &receipts, "--platform-key", "nope"])
            .status
            .code(),
        Some(3)
    );
}

fn tempfile_dir() -> PathBuf {
    let d = std::env::temp_dir().join(format!("undenia-verify-cli-{}", std::process::id()));
    std::fs::create_dir_all(&d).unwrap();
    d
}
