// SPDX-License-Identifier: Apache-2.0

//! Error type of the sensor core.

use std::path::PathBuf;

/// Errors of the sensor core.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum SensorError {
    /// Invalid configuration.
    #[error("invalid configuration: {0}")]
    Config(String),

    /// An I/O operation failed.
    #[error("{context}: {source}")]
    Io {
        /// What was being done.
        context: String,
        /// Underlying error.
        #[source]
        source: std::io::Error,
    },

    /// A file holding a secret has unsafe ownership or permissions.
    #[error("refusing to use {path}: {reason}")]
    InsecureFile {
        /// The offending file.
        path: PathBuf,
        /// Why it is refused.
        reason: String,
    },

    /// The local buffer is corrupted beyond automatic repair.
    #[error("local buffer: {0}")]
    Journal(String),

    /// The evidence format rejected an event or checkpoint.
    #[error("evidence format: {0}")]
    Format(#[from] undenia_format::FormatError),

    /// Encryption or decryption failed.
    #[error("cryptography: {0}")]
    Crypto(String),

    /// The operating system did not provide random bytes.
    #[error("random source unavailable: {0}")]
    Random(String),

    /// A transport error.
    #[error("transport: {0}")]
    Transport(String),

    /// The ingestion service reports a chain position this sensor never wrote:
    /// continuing would fork the chain.
    #[error("ingestion reports stored_seq {stored} beyond the local head {local:?}")]
    ChainDiverged {
        /// Position reported by the ingestion service.
        stored: u64,
        /// Local head, if any.
        local: Option<u64>,
    },

    /// A message from a local SDK client was rejected.
    #[error("rejected application event: {0}")]
    AppEvent(String),
}

impl SensorError {
    /// Wraps an I/O error with context.
    pub fn io(context: impl Into<String>, source: std::io::Error) -> Self {
        Self::Io {
            context: context.into(),
            source,
        }
    }
}

/// Result alias.
pub type Result<T, E = SensorError> = std::result::Result<T, E>;
