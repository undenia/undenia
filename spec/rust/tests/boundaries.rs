// SPDX-License-Identifier: Apache-2.0

//! Exact limits, counters and messages pinned down by mutation testing
//! (`.cargo/mutants.toml`, `.github/workflows/mutation.yml`): each test
//! kills mutants that the vectors and the other tests let through.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use serde_json::{json, Value};
use support::*;
use undenia_format::control::MAX_GAP_REASON_BYTES;
use undenia_format::enroll::MAX_CSR_BYTES;
use undenia_format::event::{
    DATA_STRING_SOFT_LIMIT, MAX_AGENT_ID_BYTES, MAX_AGENT_NAME_BYTES, MAX_KIND_BYTES,
};
use undenia_format::verify::FindingCode;
use undenia_format::{
    verify_export, Agent, ChainWriter, DeclaredGap, Event, EventDraft, FormatError, InclusionProof,
    Kind, Receipt, Receipts, Report, TrustedKeys, VerifyOptions, MAX_EVENT_BYTES, MAX_LINE_BYTES,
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

/// First event of a new chain with the given agent and data.
fn first_event(kind: Kind, agent: Agent, data: Value) -> Result<Event, FormatError> {
    let Value::Object(data) = data else {
        panic!("data must be an object")
    };
    ChainWriter::new(sensor("limits")).append(EventDraft {
        id: uuid("limits/0", BASE_NS / 1_000_000),
        time: time(0),
        kind,
        agent,
        data,
    })
}

#[test]
fn spec_constants() {
    // SPEC.md §3: producers truncate data strings above 64 KiB.
    assert_eq!(DATA_STRING_SOFT_LIMIT, 65_536);
    // Certificate requests of at most 16 KiB.
    assert_eq!(MAX_CSR_BYTES, 16_384);
}

#[test]
fn kind_and_agent_limits_are_inclusive() {
    let k = "a".repeat(MAX_KIND_BYTES);
    assert!(Kind::parse(&k).is_ok());
    assert!(Kind::parse(&format!("{k}a")).is_err());

    let id = "a".repeat(MAX_AGENT_ID_BYTES);
    assert!(first_event(Kind::ProcessExit, Agent::new(id.clone(), "n"), json!({})).is_ok());
    let long = format!("{id}a");
    assert!(first_event(Kind::ProcessExit, Agent::new(long, "n"), json!({})).is_err());

    let name = "n".repeat(MAX_AGENT_NAME_BYTES);
    assert!(first_event(Kind::ProcessExit, Agent::new("a", name.clone()), json!({})).is_ok());
    let long = format!("{name}n");
    assert!(first_event(Kind::ProcessExit, Agent::new("a", long), json!({})).is_err());
}

#[test]
fn event_size_limit_is_inclusive() {
    let base = first_event(Kind::ProcessExit, agent(), json!({"pad": ""}))
        .unwrap()
        .to_jcs()
        .len();
    let pad = |n: usize| json!({ "pad": "x".repeat(n) });
    let at = first_event(Kind::ProcessExit, agent(), pad(MAX_EVENT_BYTES - base)).unwrap();
    assert_eq!(at.to_jcs().len(), MAX_EVENT_BYTES);
    assert_eq!(Event::parse(&at.to_jcs()).unwrap(), at);
    assert!(matches!(
        first_event(Kind::ProcessExit, agent(), pad(MAX_EVENT_BYTES - base + 1)),
        Err(FormatError::TooLarge { .. })
    ));
}

#[test]
fn gap_reason_limit_is_inclusive() {
    let gap = |n: usize| {
        let e = first_event(
            Kind::SensorGap,
            agent(),
            json!({"from_seq": 0, "to_seq": 0, "reason": "r".repeat(n)}),
        )
        .unwrap();
        DeclaredGap::from_event(&e)
    };
    assert!(gap(MAX_GAP_REASON_BYTES).is_ok());
    assert!(gap(MAX_GAP_REASON_BYTES + 1).is_err());
}

#[test]
fn receipt_line_limit_is_inclusive() {
    let ev = s1();
    let platform = key("platform");
    let r = Receipt::sign(sensor("s1"), 9, 9, ev[9].entry_hash(), time(200), &platform).unwrap();
    let line = |len: usize| {
        let mut l = r.to_jcs();
        l.resize(len, b' ');
        l
    };
    let rs = Receipts::from_jsonl(&line(MAX_LINE_BYTES), pk("platform")).unwrap();
    assert_eq!(rs.lines[0].1.as_ref().unwrap(), &r);
    let rs = Receipts::from_jsonl(&line(MAX_LINE_BYTES + 1), pk("platform")).unwrap();
    assert_eq!(rs.lines[0].1.as_ref().unwrap_err(), "line too long");

    // The last checkpoint may be before the last stored event.
    let r = Receipt::sign(sensor("s1"), 9, 4, ev[9].entry_hash(), time(200), &platform).unwrap();
    assert_eq!(Receipt::parse(&r.to_jcs()).unwrap(), r);
}

#[test]
fn inclusion_proof_checks_the_checkpoint() {
    let ev = s1();
    let cps = vec![checkpoint_at(&ev, 4, "s1"), checkpoint_at(&ev, 9, "s1")];
    let p = InclusionProof::for_checkpoint(&cps, 0).unwrap();
    p.verify(&cps[0]).unwrap();
    assert!(p.verify(&cps[1]).is_err());
}

#[test]
fn late_checkpoints_are_checked() {
    // Checkpoints at seq 4 and 6 arrive after seq 6.
    let ev = s1();
    let mut lines = ev_lines(&ev[..7]);
    lines.push(L::C(checkpoint_at(&ev, 4, "s1")));
    lines.push(L::C(checkpoint_at(&ev, 6, "s1")));
    lines.extend(ev_lines(&ev[7..]));
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    let r = run(&lines, Some(keys_file()));
    assert!(r.findings.is_empty(), "{:?}", codes(&r));
    assert_eq!(r.sensors[0].checkpoints, 3);
    assert_eq!(r.sensors[0].last_signed_seq, Some(9));
}

#[test]
fn sensor_counters() {
    let ev = s1();
    let r = run(&standard_lines(&ev, "s1"), None);
    assert_eq!((r.sensors[0].events, r.sensors[0].checkpoints), (10, 2));

    // A checkpoint that arrives before its event is counted once matched.
    let mut lines = ev_lines(&ev[..5]);
    lines.push(L::C(checkpoint_at(&ev, 4, "s1")));
    lines.extend(ev_lines(&ev[5..9]));
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    lines.push(L::E(ev[9].clone()));
    let r = run(&lines, None);
    assert!(r.findings.is_empty(), "{:?}", codes(&r));
    assert_eq!((r.sensors[0].events, r.sensors[0].checkpoints), (10, 2));

    // The anchor of a segment counts as a checked checkpoint.
    let mut lines = vec![L::C(checkpoint_at(&ev, 4, "s1"))];
    lines.extend(ev_lines(&ev[5..]));
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    let r = run(&lines, None);
    assert!(r.findings.is_empty(), "{:?}", codes(&r));
    assert_eq!((r.sensors[0].events, r.sensors[0].checkpoints), (5, 2));
}

#[test]
fn pending_checkpoint_survives_a_hole() {
    // A checkpoint at seq 8 arrives early, then seq 3 and 4 are missing.
    let ev = s1();
    let mut lines = ev_lines(&ev[..3]);
    lines.push(L::C(checkpoint_at(&ev, 8, "s1")));
    lines.extend(ev_lines(&ev[5..9]));
    let r = run(&lines, None);
    assert!(codes(&r).contains(&FindingCode::UndeclaredGap));
    assert_eq!(r.sensors[0].last_signed_seq, Some(8));
    assert_eq!(r.sensors[0].checkpoints, 1);
}

#[test]
fn oversized_lines_are_counted() {
    let ev = s1();
    let text = format!(
        "{}\n{}\n{}\n",
        L::E(ev[0].clone()).text(),
        "x".repeat(MAX_LINE_BYTES + 1),
        L::E(ev[1].clone()).text()
    );
    let r = verify_export(text.as_bytes(), VerifyOptions::default()).unwrap();
    assert_eq!(r.lines, 3);
    assert!(codes(&r).contains(&FindingCode::LineTooLong));
}

#[test]
fn untrusted_checkpoint_beyond_the_export() {
    // The export stops at seq 4; a checkpoint at seq 9 is signed by a key
    // that is neither pinned nor in force.
    let ev = s1();
    let mut lines = ev_lines(&ev[..5]);
    lines.push(L::C(checkpoint_at(&ev, 4, "s1")));
    lines.push(L::C(checkpoint_at(&ev, 9, "intruder")));
    let r = run(&lines, Some(keys_file()));
    assert!(
        codes(&r).contains(&FindingCode::UntrustedKey),
        "{:?}",
        codes(&r)
    );
    assert!(!codes(&r).contains(&FindingCode::MissingSignedEvents));

    // Signed by the pinned key: the events after seq 4 are missing.
    let mut lines = ev_lines(&ev[..5]);
    lines.push(L::C(checkpoint_at(&ev, 4, "s1")));
    lines.push(L::C(checkpoint_at(&ev, 9, "s1")));
    let r = run(&lines, Some(keys_file()));
    let f = r
        .findings
        .iter()
        .find(|f| f.code == FindingCode::MissingSignedEvents)
        .unwrap();
    assert_eq!((f.seq, f.to_seq), (Some(5), Some(9)));
}

#[test]
fn keys_file_errors() {
    let s = sensor("s1").to_string();
    let k = pk("s1").to_string();
    let v2 = |from: Value, until: Value| {
        let entry = json!({"key": k.clone(), "from_seq": from, "until_seq": until});
        json!({"v": 2, "sensors": {s.clone(): [entry]}})
    };
    let parse = |v: Value| TrustedKeys::from_json(v.to_string().as_bytes());
    assert!(parse(v2(json!(9_007_199_254_740_991u64), Value::Null)).is_ok());
    assert!(parse(v2(json!(9_007_199_254_740_992u64), Value::Null)).is_err());
    // A key valid for one position only.
    assert!(parse(v2(json!(5), json!(5))).is_ok());
    assert!(parse(v2(json!(5), json!(4))).is_err());
    let err = parse(json!({"sensors": {s.clone(): [1]}})).unwrap_err();
    assert!(err.to_string().contains("key must be a string"), "{err}");
}

#[test]
fn unsigned_messages_name_the_events() {
    let ev = s1();
    let message = |lines: &[L]| {
        let r = run(lines, None);
        r.findings
            .iter()
            .find(|f| f.code == FindingCode::UnsignedEvents)
            .map(|f| f.message.clone())
            .unwrap()
    };
    let mut one = ev_lines(&ev[..5]);
    one.push(L::C(checkpoint_at(&ev, 4, "s1")));
    one.push(L::E(ev[5].clone()));
    assert!(message(&one).starts_with("the event at seq 5 is not covered"));
    let mut many = ev_lines(&ev[..5]);
    many.push(L::C(checkpoint_at(&ev, 4, "s1")));
    many.extend(ev_lines(&ev[5..]));
    assert!(message(&many).starts_with("the events at seq 5 to 9 are not covered"));
}
