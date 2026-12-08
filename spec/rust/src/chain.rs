// SPDX-License-Identifier: Apache-2.0

//! Building and checking hash chains (§4).

use ed25519_dalek::SigningKey;
use thiserror::Error;

use crate::bytes::Hash256;
use crate::checkpoint::{Checkpoint, CheckpointSigner};
use crate::error::{FormatError, Result};
use crate::event::{Event, EventDraft, FORMAT_VERSION};
use crate::ids::{Timestamp, Uuid7};
use crate::json::MAX_SAFE_INTEGER;

/// Appends events to one sensor's chain, filling `v`, `sensor`, `seq` and `prev`.
///
/// The writer keeps only the last position and hash. Persist
/// ([`ChainWriter::next_seq`], [`ChainWriter::prev`]) durably together with
/// the events, and restore with [`ChainWriter::resume`] after a restart.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ChainWriter {
    sensor: Uuid7,
    next_seq: u64,
    prev: Hash256,
}

impl ChainWriter {
    /// Starts a new chain at `seq = 0`.
    pub fn new(sensor: Uuid7) -> Self {
        Self {
            sensor,
            next_seq: 0,
            prev: Hash256::ZERO,
        }
    }

    /// Resumes a chain: the next event gets `next_seq`, with `prev` the entry
    /// hash of the event at `next_seq − 1`.
    pub fn resume(sensor: Uuid7, next_seq: u64, prev: Hash256) -> Result<Self> {
        if next_seq > MAX_SAFE_INTEGER {
            return Err(FormatError::SeqOverflow);
        }
        if next_seq == 0 && prev != Hash256::ZERO {
            return Err(FormatError::field("prev", "must be zero at seq 0"));
        }
        Ok(Self {
            sensor,
            next_seq,
            prev,
        })
    }

    /// The sensor of this chain.
    pub fn sensor(&self) -> Uuid7 {
        self.sensor
    }

    /// The `seq` the next event will get.
    pub fn next_seq(&self) -> u64 {
        self.next_seq
    }

    /// The `prev` the next event will get.
    pub fn prev(&self) -> Hash256 {
        self.prev
    }

    /// The current head `(seq, entry_hash)`, or `None` for an empty chain.
    pub fn head(&self) -> Option<(u64, Hash256)> {
        self.next_seq.checked_sub(1).map(|s| (s, self.prev))
    }

    /// Appends an event. On error the chain is unchanged.
    pub fn append(&mut self, draft: EventDraft) -> Result<Event> {
        if self.next_seq > MAX_SAFE_INTEGER {
            return Err(FormatError::SeqOverflow);
        }
        let e = Event {
            v: FORMAT_VERSION,
            id: draft.id,
            sensor: self.sensor,
            seq: self.next_seq,
            time: draft.time,
            kind: draft.kind,
            agent: draft.agent,
            data: draft.data,
            prev: self.prev,
        };
        e.validate()?;
        self.prev = e.entry_hash();
        self.next_seq += 1;
        Ok(e)
    }

    /// Signs the current head. Fails on an empty chain.
    pub fn checkpoint(&self, time: Timestamp, signing_key: &SigningKey) -> Result<Checkpoint> {
        let (seq, head) = self
            .head()
            .ok_or(FormatError::field("seq", "cannot sign an empty chain"))?;
        Checkpoint::sign(self.sensor, seq, head, time, signing_key)
    }

    /// Signs the current head through a [`CheckpointSigner`] (for example a
    /// hardware-backed key). Fails on an empty chain.
    pub fn checkpoint_with<S: CheckpointSigner + ?Sized>(
        &self,
        time: Timestamp,
        signer: &S,
    ) -> core::result::Result<Checkpoint, S::Error> {
        let (seq, head) = self
            .head()
            .ok_or(FormatError::field("seq", "cannot sign an empty chain"))?;
        Checkpoint::sign_with(self.sensor, seq, head, time, signer)
    }
}

/// Why a slice of events is not a valid chain segment.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
#[non_exhaustive]
pub enum ChainError {
    /// No events.
    #[error("empty segment")]
    Empty,
    /// Event `index` belongs to another sensor.
    #[error("event {index} belongs to another sensor")]
    SensorMismatch {
        /// Position in the slice.
        index: usize,
    },
    /// Event `index` does not have the expected `seq`.
    #[error("event {index} has seq {found}, expected {expected}")]
    SeqMismatch {
        /// Position in the slice.
        index: usize,
        /// Expected sequence number.
        expected: u64,
        /// Actual sequence number.
        found: u64,
    },
    /// Event `index` has a `prev` that is not the hash of the event before it
    /// (or of the anchor / zero for the first event).
    #[error("event {index} does not link to its predecessor")]
    PrevMismatch {
        /// Position in the slice.
        index: usize,
    },
    /// The segment starts at `seq > 0` and no anchor head was given.
    #[error("segment starts at seq {0} without an anchor")]
    Unanchored(u64),
}

/// Checks that `events` form one contiguous chain segment and returns its head.
///
/// `anchor` is the head of the checkpoint at `s − 1` when the segment starts
/// at `s > 0`; it is ignored for a segment starting at `0`. Signatures are not
/// checked here: verify a checkpoint at the returned head for that.
pub fn verify_segment(
    events: &[Event],
    anchor: Option<Hash256>,
) -> core::result::Result<Hash256, ChainError> {
    let first = events.first().ok_or(ChainError::Empty)?;
    let mut expected_prev = if first.seq == 0 {
        Hash256::ZERO
    } else {
        anchor.ok_or(ChainError::Unanchored(first.seq))?
    };
    for (index, e) in events.iter().enumerate() {
        if e.sensor != first.sensor {
            return Err(ChainError::SensorMismatch { index });
        }
        let expected = first.seq + index as u64;
        if e.seq != expected {
            return Err(ChainError::SeqMismatch {
                index,
                expected,
                found: e.seq,
            });
        }
        if e.prev != expected_prev {
            return Err(ChainError::PrevMismatch { index });
        }
        expected_prev = e.entry_hash();
    }
    Ok(expected_prev)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use crate::event::{Agent, Kind};
    use serde_json::Map;

    fn draft(i: u64) -> EventDraft {
        EventDraft {
            id: Uuid7::from_parts(i, [i as u8; 10]),
            time: Timestamp::from_unix_nanos(i).unwrap(),
            kind: Kind::SensorHealth,
            agent: Agent::new("a", "n"),
            data: Map::new(),
        }
    }

    fn chain(n: u64) -> (ChainWriter, Vec<Event>) {
        let mut w = ChainWriter::new(Uuid7::from_parts(9, [9; 10]));
        let ev = (0..n).map(|i| w.append(draft(i)).unwrap()).collect();
        (w, ev)
    }

    #[test]
    fn writer_links_events() {
        let (w, ev) = chain(5);
        assert_eq!(ev[0].prev, Hash256::ZERO);
        for i in 1..5 {
            assert_eq!(ev[i].prev, ev[i - 1].entry_hash());
            assert_eq!(ev[i].seq, i as u64);
        }
        assert_eq!(w.head(), Some((4, ev[4].entry_hash())));
        assert_eq!(verify_segment(&ev, None).unwrap(), ev[4].entry_hash());
        assert_eq!(w.next_seq(), 5);
        assert_eq!(w.prev(), ev[4].entry_hash());
        let key = SigningKey::from_bytes(&[1; 32]);
        let cp = w
            .checkpoint(Timestamp::from_unix_nanos(9).unwrap(), &key)
            .unwrap();
        assert_eq!(cp.seq, 4);
        assert_eq!(cp.head, ev[4].entry_hash());
        cp.verify_signature().unwrap();
        let via_signer = w
            .checkpoint_with(Timestamp::from_unix_nanos(9).unwrap(), &key)
            .unwrap();
        assert_eq!(via_signer, cp);
    }

    #[test]
    fn empty_writer() {
        let w = ChainWriter::new(Uuid7::from_parts(9, [9; 10]));
        assert_eq!(w.head(), None);
        let key = SigningKey::from_bytes(&[1; 32]);
        assert!(w
            .checkpoint(Timestamp::from_unix_nanos(9).unwrap(), &key)
            .is_err());
        assert!(w
            .checkpoint_with(Timestamp::from_unix_nanos(9).unwrap(), &key)
            .is_err());
        assert_eq!(w.sensor(), Uuid7::from_parts(9, [9; 10]));
    }

    #[test]
    fn resume_and_segment() {
        let (w, ev) = chain(6);
        let mut r = ChainWriter::resume(w.sensor(), 3, ev[2].entry_hash()).unwrap();
        let e3 = r.append(draft(3)).unwrap();
        assert_eq!(e3, ev[3]);
        assert_eq!(
            verify_segment(&ev[3..], Some(ev[2].entry_hash())).unwrap(),
            ev[5].entry_hash()
        );
        assert_eq!(
            verify_segment(&ev[3..], None),
            Err(ChainError::Unanchored(3))
        );
        assert_eq!(
            verify_segment(&ev[3..], Some(Hash256::ZERO)),
            Err(ChainError::PrevMismatch { index: 0 })
        );
        assert!(ChainWriter::resume(w.sensor(), 0, ev[0].entry_hash()).is_err());
        assert!(ChainWriter::resume(w.sensor(), 1 << 53, Hash256::ZERO).is_err());
        let mut full = ChainWriter::resume(w.sensor(), MAX_SAFE_INTEGER, Hash256([1; 32])).unwrap();
        full.append(draft(1)).unwrap();
        assert_eq!(full.append(draft(2)), Err(FormatError::SeqOverflow));
    }

    #[test]
    fn segment_errors() {
        let (_, ev) = chain(4);
        assert_eq!(verify_segment(&[], None), Err(ChainError::Empty));
        let mut swapped = ev.clone();
        swapped.swap(1, 2);
        assert!(matches!(
            verify_segment(&swapped, None),
            Err(ChainError::SeqMismatch { index: 1, .. })
        ));
        let mut modified = ev.clone();
        modified[1].data.insert("x".into(), 1.into());
        assert_eq!(
            verify_segment(&modified, None),
            Err(ChainError::PrevMismatch { index: 2 })
        );
        let mut other = ev.clone();
        other[3].sensor = Uuid7::from_parts(1, [1; 10]);
        assert_eq!(
            verify_segment(&other, None),
            Err(ChainError::SensorMismatch { index: 3 })
        );
    }

    #[test]
    fn invalid_draft_leaves_chain_unchanged() {
        let (mut w, _) = chain(2);
        let before = w.clone();
        let mut d = draft(5);
        d.data.insert("f".into(), serde_json::json!(0.5));
        assert!(w.append(d).is_err());
        assert_eq!(w, before);
    }
}
