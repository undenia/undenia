// SPDX-License-Identifier: Apache-2.0

//! Transports from the local buffer to an ingestion service.
//!
//! A transport opens a [`Session`]: a stream of [`proto::Batch`] going out
//! and a stream of acknowledgements ([`Ack`], from `BatchAck`) coming back.
//! The first batch of every session is a *hello*: a batch with the sensor id
//! and no events, to which the service answers with its current position so
//! that the sensor resumes exactly where the service stands. Services must
//! treat a re-sent event with the same position and entry hash as a
//! duplicate, not as an error (SPEC §9).

use std::future::Future;
use std::pin::Pin;

use tokio::sync::mpsc;
use tokio_stream::Stream;

use crate::error::Result;

pub mod file;
pub mod grpc;

/// Generated Protobuf and gRPC types of `spec/proto/undenia/v1/event.proto`.
#[allow(
    missing_docs,
    clippy::all,
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic
)]
pub mod proto {
    tonic::include_proto!("undenia.v1");
}

/// Boxed future.
pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;
/// Stream of acknowledgements.
pub type AckStream = Pin<Box<dyn Stream<Item = Result<Ack>> + Send>>;

/// What a service reports as durably stored for the sensor.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Ack {
    /// Every event up to and including this position is stored.
    Upto(u64),
    /// `stored_seq = 0` without `has_stored`: nothing is stored, or (from a
    /// service that predates `has_stored`) only event 0. The sensor re-sends
    /// from position 0 and the service deduplicates.
    ZeroOrNothing,
}

impl Ack {
    /// Reads a `BatchAck`. A `stored_seq` above 0 is a position whatever
    /// `has_stored` says, so services that never set it keep working.
    pub fn from_proto(a: &proto::BatchAck) -> Self {
        if a.has_stored || a.stored_seq > 0 {
            Self::Upto(a.stored_seq)
        } else {
            Self::ZeroOrNothing
        }
    }
}

/// An open upload session.
pub struct Session {
    /// Outgoing batches.
    pub tx: mpsc::Sender<proto::Batch>,
    /// Incoming acknowledgements.
    pub acks: AckStream,
    /// Position already known to the transport (`Some(None)`: nothing
    /// stored). `None`: ask the service with a hello batch.
    pub resume: Option<Option<u64>>,
}

impl std::fmt::Debug for Session {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Session")
    }
}

/// Something that opens upload sessions.
pub trait Transport: Send + Sync {
    /// Opens a session.
    fn connect(&self) -> BoxFuture<'_, Result<Session>>;
    /// Short description for logs (no secrets).
    fn describe(&self) -> String;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ack_from_proto() {
        let ack = |stored_seq, has_stored| {
            Ack::from_proto(&proto::BatchAck {
                stored_seq,
                has_stored,
            })
        };
        assert_eq!(ack(0, false), Ack::ZeroOrNothing);
        assert_eq!(ack(0, true), Ack::Upto(0));
        assert_eq!(ack(7, true), Ack::Upto(7));
        // Services that predate has_stored.
        assert_eq!(ack(7, false), Ack::Upto(7));
    }
}
