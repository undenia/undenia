// SPDX-License-Identifier: Apache-2.0

//! macOS bridge of the Undenia sensor.
//!
//! The Endpoint Security system extension (Swift, `sensor/macos`) links this
//! crate as a static library and runs the shared sensor core
//! (`undenia-sensor-core`) **in its own process**: it encodes each Endpoint
//! Security message as a small JSON observation ([`observation`]) and
//! submits it through the C interface ([`ffi`], header
//! `sensor/macos/Sources/CUndeniaSensor/include/undenia_sensor.h`).
//!
//! Why in-process rather than a separate daemon over XPC: the system
//! extension is the best protected process macOS offers to a third party
//! (signed, notarized, approved by the user or MDM, launched by the system,
//! files under SIP), so keeping the chain, the keys and the buffer in it
//! removes an inter-process channel to authenticate on both ends and a
//! second, less protected, root process to defend. See `sensor/macos/README.md`.
//!
//! [`ffi`] is the only module with `unsafe` code.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod bridge;
pub mod config;
pub mod error;
pub mod ffi;
pub mod observation;

pub use error::{MacError, Result};
