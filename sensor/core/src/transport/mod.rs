// SPDX-License-Identifier: Apache-2.0

//! Transports from the local buffer to an ingestion service.
//!
//! A transport opens a [`Session`]: a stream of [`proto::Batch`] going out
//! and a stream of acknowledged positions (`BatchAck.stored_seq`) coming
//! back. The first batch of every session is a *hello*: a batch with the
//! sensor id and no events, to which the service answers with its current
//! `stored_seq` so that the sensor resumes exactly where the service stands.
//! Services must treat a re-sent event with the same position and entry hash
//! as a duplicate, not as an error.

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
/// Stream of acknowledged positions.
pub type AckStream = Pin<Box<dyn Stream<Item = Result<u64>> + Send>>;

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
