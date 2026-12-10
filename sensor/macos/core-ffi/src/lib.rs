// SPDX-License-Identifier: Apache-2.0

//! macOS sensor.
//!
//! Two ways to capture, one chain:
//!
//! - **User space** (released): the `undenia-sensor-macos` daemon, run by
//!   launchd, samples the process table with public interfaces only
//!   (libproc, kqueue, FSEvents: [`userspace`], [`macos`]) and needs no
//!   restricted entitlement. Its capture is best effort: every captured
//!   event carries `"completeness": "best_effort"` (SPEC §6).
//! - **Endpoint Security** (kept in the repository, not shipped until Apple
//!   grants the entitlement): the system extension described below.
//!
//! At start the daemon detects whether the extension captures
//! ([`capture_mode`]); a capture lock ([`capture_lock`]) ensures that only
//! one of them writes the chain.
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
//! [`ffi`] and [`macos`] (macOS only) are the only modules with `unsafe`
//! code.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod bridge;
#[cfg(unix)]
pub mod capture_lock;
pub mod capture_mode;
pub mod config;
#[cfg(unix)]
pub mod daemon;
pub mod error;
pub mod ffi;
#[cfg(target_os = "macos")]
pub mod macos;
pub mod observation;
pub mod userspace;

pub use error::{MacError, Result};

/// `check-config`: validates the configuration file with the macOS defaults
/// and the `[platform]` settings of the user-space daemon.
pub fn daemon_config_check(path: &std::path::Path) -> std::result::Result<(), String> {
    let cfg = config::load(path).map_err(|e| e.to_string())?;
    config::MacSettings::from_table(&cfg.platform).map_err(|e| e.to_string())?;
    println!("configuration OK");
    Ok(())
}
