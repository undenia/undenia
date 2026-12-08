// SPDX-License-Identifier: Apache-2.0

//! Errors of the Windows capture layer.

/// Errors of the Windows capture layer.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum WinError {
    /// Invalid configuration.
    #[error("invalid configuration: {0}")]
    Config(String),

    /// An error of the sensor core.
    #[error(transparent)]
    Core(#[from] undenia_sensor_core::SensorError),

    /// An I/O operation failed.
    #[error("{context}: {source}")]
    Io {
        /// What was being done.
        context: String,
        /// Underlying error.
        #[source]
        source: std::io::Error,
    },

    /// A Windows API call failed.
    #[error("{api} failed with error {code:#010x}")]
    Api {
        /// Name of the function.
        api: &'static str,
        /// `GetLastError()`, `HRESULT` or `NTSTATUS`.
        code: u32,
    },

    /// A protected key blob is invalid or was not made on this machine.
    #[error("key store: {0}")]
    KeyStore(String),

    /// ETW session error.
    #[error("ETW: {0}")]
    Etw(String),

    /// Protocol error with the minifilter.
    #[error("driver: {0}")]
    Driver(String),

    /// Service control error.
    #[error("service: {0}")]
    Service(String),
}

impl WinError {
    /// Wraps an I/O error with context.
    pub fn io(context: impl Into<String>, source: std::io::Error) -> Self {
        Self::Io {
            context: context.into(),
            source,
        }
    }
}

/// Result alias.
pub type Result<T, E = WinError> = std::result::Result<T, E>;
