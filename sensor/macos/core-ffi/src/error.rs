// SPDX-License-Identifier: Apache-2.0

//! Errors of the macOS bridge.

/// Errors of the macOS bridge.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum MacError {
    /// Invalid configuration.
    #[error("invalid configuration: {0}")]
    Config(String),
    /// Error of the sensor core.
    #[error(transparent)]
    Core(#[from] undenia_sensor_core::SensorError),
    /// Invalid argument from the caller.
    #[error("invalid argument: {0}")]
    Argument(String),
    /// Runtime error.
    #[error("runtime: {0}")]
    Runtime(String),
}

/// Result alias.
pub type Result<T, E = MacError> = std::result::Result<T, E>;
