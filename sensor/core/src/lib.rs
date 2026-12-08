// SPDX-License-Identifier: Apache-2.0

//! Platform-independent core of the Undenia sensor.
//!
//! Capture layers (eBPF on Linux, ETW on Windows, Endpoint Security on macOS)
//! translate what they observe into [`model::Capture`] values and push them
//! into a [`pipeline::CaptureSender`]. The core:
//!
//! - recognizes AI agent processes ([`rules`]) and follows their descendants
//!   ([`tracker`]), dropping everything else;
//! - masks secrets in command lines ([`redact`]);
//! - chains the events with `undenia-format` and signs checkpoints with the
//!   sensor key ([`keys`], [`pipeline`]);
//! - writes them to an encrypted, bounded, crash-safe journal ([`journal`]);
//! - uploads them over gRPC with mutual TLS, to a community server, or to
//!   local export files ([`transport`], [`uploader`]);
//! - accepts application events from SDKs over a local socket ([`sdk`]);
//! - reports its health as `sensor.health` events and, optionally, Prometheus
//!   metrics ([`stats`], [`metrics`]).
//!
//! [`runtime`] wires the parts together in the order that a privileged
//! capture layer needs (load secrets, drop privileges, start).

#![forbid(unsafe_code)]
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod config;
pub mod enroll;
pub mod error;
pub mod health;
pub mod ids;
pub mod journal;
pub mod keys;
pub mod metrics;
pub mod model;
pub mod pipeline;
pub mod redact;
pub mod rules;
pub mod runtime;
pub mod sdk;
pub mod secure_file;
pub mod stats;
pub mod tracker;
pub mod transport;
pub mod uploader;

pub use error::{Result, SensorError};

/// Re-exported so that capture layers use the same version.
pub use undenia_format;
