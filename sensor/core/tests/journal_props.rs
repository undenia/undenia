// SPDX-License-Identifier: Apache-2.0

//! Property tests: the journal survives a crash at any byte, and the chain
//! resumed after it always verifies.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

mod common;

use std::fs::OpenOptions;
use std::sync::{Arc, Mutex};

use common::*;
use ed25519_dalek::SigningKey;
use proptest::prelude::*;
use undenia_sensor_core::journal::{Journal, JournalKey, JournalLimits, Record};
use undenia_sensor_core::keys::FileSigner;
use undenia_sensor_core::undenia_format::{
    Agent, ChainWriter, Checkpoint, EventDraft, Kind, Status, Uuid7,
};

fn limits() -> JournalLimits {
    JournalLimits {
        max_bytes: 1 << 20,
        segment_bytes: 4096,
        reserve_bytes: 64 * 1024,
    }
}

fn draft(i: u64, size: usize) -> EventDraft {
    EventDraft {
        id: Uuid7::from_parts(1_765_000_000_000 + i, [3; 10]),
        time: ts(i),
        kind: Kind::FileOpen,
        agent: Agent::new("a:1", "A"),
        data: serde_json::json!({"pid": 1, "path": "x".repeat(size)})
            .as_object()
            .unwrap()
            .clone(),
    }
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(48))]

    /// Write events (and checkpoints), cut the newest segment at an
    /// arbitrary byte, reopen: what is left is a prefix of what was written,
    /// the chain resumes from it, and the full export verifies without any
    /// tampering finding.
    #[test]
    fn crash_at_any_byte(sizes in proptest::collection::vec(0usize..600, 1..40), cut in 0.0f64..1.0, cp_every in 1usize..8) {
        let tmp = tempfile::tempdir().unwrap();
        let dir = tmp.path().join("j");
        let key = JournalKey::from_bytes([7; 32]);
        let sk = FileSigner::from_key(SigningKey::from_bytes(&[8; 32]));
        let sensor = Uuid7::from_parts(1_765_000_000_000, [4; 10]);
        let mut written = Vec::new();
        {
            let (mut j, _) = Journal::open(&dir, &key, limits()).unwrap();
            let mut chain = ChainWriter::new(sensor);
            for (i, s) in sizes.iter().enumerate() {
                let e = chain.append(draft(i as u64, *s)).unwrap();
                let r = Record::Event { seq: e.seq, jcs: e.to_jcs() };
                prop_assert!(j.append(&r, false).unwrap());
                written.push(r);
                if (i + 1) % cp_every == 0 {
                    let (seq, head) = chain.head().unwrap();
                    let cp = Checkpoint::sign_with(sensor, seq, head, ts(i as u64), &sk).unwrap();
                    let r = Record::Checkpoint { seq, jcs: cp.to_jcs() };
                    prop_assert!(j.append(&r, true).unwrap());
                    written.push(r);
                }
            }
            j.sync().unwrap();
        }
        // Cut the newest segment.
        let mut segs: Vec<_> = std::fs::read_dir(&dir).unwrap()
            .filter_map(|e| e.ok())
            .map(|e| e.path())
            .filter(|p| p.extension().is_some_and(|x| x == "seg"))
            .collect();
        segs.sort();
        let last = segs.last().unwrap();
        let len = std::fs::metadata(last).unwrap().len();
        let at = ((len as f64) * cut) as u64;
        OpenOptions::new().write(true).open(last).unwrap().set_len(at).unwrap();

        let (j, rec) = Journal::open(&dir, &key, limits()).unwrap();
        let j = Arc::new(Mutex::new(j));
        let export = export_journal(&j);
        let kept = records(&export);
        prop_assert!(kept.len() <= written.len());
        for (k, w) in kept.iter().zip(&written) {
            prop_assert_eq!(k, &serde_json::from_slice::<serde_json::Value>(w.jcs()).unwrap());
        }
        let last_event = written.iter().take(kept.len()).rfind(|r| matches!(r, Record::Event { .. }));
        prop_assert_eq!(rec.head.map(|h| h.0), last_event.map(|r| r.seq()));

        // Resume the chain, sign it, and verify the whole export.
        let mut chain = match rec.head {
            Some((s, h)) => ChainWriter::resume(sensor, s + 1, h).unwrap(),
            None => ChainWriter::new(sensor),
        };
        {
            let mut g = j.lock().unwrap();
            for i in 0..3u64 {
                let e = chain.append(draft(1000 + i, 10)).unwrap();
                g.append(&Record::Event { seq: e.seq, jcs: e.to_jcs() }, false).unwrap();
            }
            let (seq, head) = chain.head().unwrap();
            let cp = Checkpoint::sign_with(sensor, seq, head, ts(5000), &sk).unwrap();
            g.append(&Record::Checkpoint { seq, jcs: cp.to_jcs() }, true).unwrap();
        }
        let report = verify(&export_journal(&j));
        prop_assert_eq!(report.status, Status::Intact, "{:?}", report);
    }
}
