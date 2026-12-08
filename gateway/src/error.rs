// SPDX-License-Identifier: Apache-2.0

//! Error types.

use thiserror::Error;

/// Errors raised while loading or validating configuration.
#[derive(Debug, Error)]
#[non_exhaustive]
pub enum ConfigError {
    /// The file could not be read.
    #[error("cannot read {path}: {source}")]
    Io {
        /// Path of the file.
        path: String,
        /// Underlying error.
        source: std::io::Error,
    },
    /// The YAML is malformed or does not match the schema.
    #[error("invalid YAML in {path}: {message}")]
    Yaml {
        /// Path of the file.
        path: String,
        /// Parser message.
        message: String,
    },
    /// A value is out of range or inconsistent.
    #[error("invalid configuration: {0}")]
    Invalid(String),
    /// A required secret is missing or malformed. The message never contains
    /// the secret itself.
    #[error("secret {name}: {reason}")]
    Secret {
        /// Name of the environment variable or file.
        name: String,
        /// Why it was rejected.
        reason: &'static str,
    },
}

impl ConfigError {
    pub(crate) fn invalid(msg: impl Into<String>) -> Self {
        Self::Invalid(msg.into())
    }
}

/// Errors raised by the evidence recorder.
#[derive(Debug, Error)]
#[non_exhaustive]
pub enum RecordError {
    /// The event could not be built or chained.
    #[error("format: {0}")]
    Format(#[from] undenia_format::FormatError),
    /// Journal or blob storage failed.
    #[error("storage: {0}")]
    Io(#[from] std::io::Error),
    /// Encryption of a body failed.
    #[error("body encryption failed")]
    Crypto,
    /// The recorder is shutting down.
    #[error("recorder closed")]
    Closed,
}
