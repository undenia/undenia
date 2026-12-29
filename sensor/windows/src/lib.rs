// SPDX-License-Identifier: Apache-2.0

//! Windows capture layer of the Undenia sensor.
//!
//! The `undenia-sensor.exe` service observes AI agents with Event Tracing for
//! Windows and hands the observations to the platform-independent core
//! (`undenia-sensor-core`), which attributes them to agents, chains, signs,
//! buffers and uploads them.
//!
//! The platform-independent parts are compiled and tested on every OS:
//!
//! - [`decode`]: ETW kernel events to capture model (SPEC §6);
//! - [`paths`]: NT device paths to Win32 paths;
//! - [`cmdline`]: Windows command-line splitting;
//! - [`config`]: Windows defaults and the `[windows]` section;
//! - [`control`]: administration requests (`enroll`, `pubkey`) to the service;
//! - [`keystore`]: protected key file format and the protector abstraction;
//! - [`security`]: security descriptors of files, pipe and service;
//! - [`driver_proto`]: messages of the minifilter driver;
//! - [`capture_mode`]: ETW-only or ETW + minifilter, detection of the
//!   optional driver at start and supervision when it goes away.
//!
//! The [`windows`] module (Windows only) holds the system bindings: ETW
//! session, DPAPI/TPM protectors, ACLs, SDK and control pipes, minifilter port and
//! the service itself. It is the only place with `unsafe` code; each block
//! documents why it is sound.

#![cfg_attr(not(windows), forbid(unsafe_code))]
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod capture_mode;
pub mod cmdline;
pub mod config;
pub mod control;
pub mod decode;
pub mod driver_proto;
pub mod error;
pub mod keystore;
pub mod paths;
pub mod security;

#[cfg(windows)]
pub mod windows;

pub use error::{Result, WinError};

/// Name of the Windows service.
pub const SERVICE_NAME: &str = "UndeniaSensor";
/// Display name of the Windows service.
pub const SERVICE_DISPLAY_NAME: &str = "Undenia Sensor";
/// Event log source.
pub const EVENT_SOURCE: &str = "Undenia Sensor";
