// SPDX-License-Identifier: Apache-2.0

//! Linux capture layer of the Undenia sensor.
//!
//! - [`decode`]: ring buffer records of the eBPF programs;
//! - [`assemble`]: records to [`undenia_sensor_core::model::Capture`] values;
//! - [`procfs`]: process enrichment and the start-up scan;
//! - [`tracefs`]: tracepoint layouts of the running kernel;
//! - [`loader`], [`source`]: Aya loading, attaching and reading (Linux);
//! - [`perf`]: perf events that newer kernels need on every CPU (Linux);
//! - [`privileges`]: capability checks and privilege drop (Linux);
//! - [`settings`]: the `[platform]` section of the configuration.
//!
//! The eBPF programs themselves live in `sensor/linux/ebpf` (nightly,
//! `bpfel-unknown-none`), outside the Cargo workspace.

#![deny(unsafe_code)]
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod assemble;
pub mod decode;
pub mod procfs;
pub mod settings;
pub mod tracefs;

#[cfg(target_os = "linux")]
pub mod loader;
#[cfg(target_os = "linux")]
pub mod perf;
#[cfg(target_os = "linux")]
pub mod privileges;
#[cfg(target_os = "linux")]
pub mod source;
