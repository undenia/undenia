// SPDX-License-Identifier: Apache-2.0

//! Reference implementation of the Undenia evidence format, version 1.
//!
//! The normative specification is `spec/SPEC.md` in the Undenia repository.
//! This crate provides:
//!
//! - strict parsing of untrusted lines ([`json`], [`Line`], [`Event`], [`Checkpoint`]);
//! - RFC 8785 canonical JSON ([`jcs`]) and entry hashes ([`Event::entry_hash`]);
//! - chain construction ([`ChainWriter`]) and checks ([`verify_segment`]);
//! - Ed25519 checkpoints ([`Checkpoint::sign`], [`Checkpoint::verify_signature`]),
//!   signed with a key held outside the process through [`CheckpointSigner`]
//!   ([`Checkpoint::sign_with`]) or [`UnsignedCheckpoint`], and key rotation
//!   ([`KeyRotation`]);
//! - a streaming export verifier ([`Verifier`], [`verify_reader`]) that tells
//!   tampered exports from incomplete ones;
//! - RFC 6962 Merkle trees for anchoring ([`merkle`]).
//!
//! ```
//! use undenia_format::{Agent, ChainWriter, EventDraft, Kind, Timestamp, Uuid7};
//! use undenia_format::{verify_export, Status, VerifyOptions};
//! use ed25519_dalek::SigningKey;
//!
//! # fn main() -> Result<(), Box<dyn std::error::Error>> {
//! let key = SigningKey::from_bytes(&[42u8; 32]); // use a real secret key
//! let sensor = Uuid7::from_parts(1_765_000_000_000, [1; 10]);
//! let mut chain = ChainWriter::new(sensor);
//! let mut export = Vec::new();
//! for i in 0..3u64 {
//!     let event = chain.append(EventDraft {
//!         id: Uuid7::from_parts(1_765_000_000_000 + i, [2; 10]),
//!         time: Timestamp::from_unix_nanos(1_765_000_000_000_000_000 + i).unwrap(),
//!         kind: Kind::ProcessExit,
//!         agent: Agent::new("agent-1", "Coding agent"),
//!         data: serde_json::json!({"pid": 4242, "code": 0}).as_object().unwrap().clone(),
//!     })?;
//!     export.extend(event.to_jcs());
//!     export.push(b'\n');
//! }
//! let cp = chain.checkpoint(Timestamp::from_unix_nanos(1_765_000_001_000_000_000).unwrap(), &key)?;
//! export.extend(cp.to_jcs());
//! export.push(b'\n');
//!
//! let report = verify_export(&export, VerifyOptions::default())?;
//! assert_eq!(report.status, Status::Intact);
//! # Ok(())
//! # }
//! ```

#![forbid(unsafe_code)]
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod bytes;
pub mod chain;
pub mod checkpoint;
pub mod control;
pub mod enroll;
pub mod error;
pub mod event;
pub mod ids;
pub mod jcs;
pub mod json;
pub mod line;
pub mod merkle;
pub mod receipt;
pub mod verify;

pub use bytes::{Hash256, PublicKey, SignatureBytes};
pub use chain::{verify_segment, ChainError, ChainWriter};
pub use checkpoint::{
    Checkpoint, CheckpointSigner, UnsignedCheckpoint, ANCHOR_LEAF_DOMAIN, CHECKPOINT_DOMAIN,
};
pub use control::{DeclaredGap, KeyRotation, KEY_ROTATION_DOMAIN};
pub use enroll::{
    csr_pem_to_der, csr_spki_sha256, enroll_proof_message, sign_enroll_proof, verify_enroll_proof,
    ENROLL_PROOF_DOMAIN,
};
pub use error::{FormatError, Result};
pub use event::{Agent, Event, EventDraft, Kind, ENTRY_DOMAIN, FORMAT_VERSION, MAX_EVENT_BYTES};
pub use ids::{Timestamp, Uuid7};
pub use json::{MAX_DEPTH, MAX_LINE_BYTES, MAX_SAFE_INTEGER};
pub use line::{Line, LineReader, RawLine};
pub use merkle::InclusionProof;
pub use receipt::{Receipt, Receipts, RECEIPT_DOMAIN};
pub use verify::{
    is_best_effort, verify_export, verify_reader, Finding, FindingCode, KeyValidity, Report,
    SensorReport, Severity, Status, TrustedKeys, Verifier, VerifyError, VerifyOptions,
    COMPLETENESS_BEST_EFFORT, COMPLETENESS_EXHAUSTIVE, COMPLETENESS_MEMBER,
};

/// Re-exported so that users sign with the same version of the library.
pub use ed25519_dalek;
