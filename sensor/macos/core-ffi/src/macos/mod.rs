// SPDX-License-Identifier: Apache-2.0

//! macOS implementations of the user-space capture traits: libproc and
//! `sysctl` ([`libproc::LibProc`]), kqueue ([`kqueue::Kqueue`]), FSEvents
//! ([`fsevents::FsEvents`]), the Endpoint Security probe
//! ([`probe::SystemProbe`]) and the resource usage sampler
//! ([`usage::sample`]).
//!
//! This is the only module of the user-space sensor that calls C
//! interfaces, so it is the only one where `unsafe` is allowed. Every block
//! carries a `// SAFETY:` comment; buffers handed to the kernel are owned,
//! sized and zero-initialized Rust values, and every length the kernel
//! returns is checked before use. None of these interfaces needs a
//! restricted entitlement.

#![allow(unsafe_code)]

pub mod fsevents;
pub mod kqueue;
pub mod libproc;
pub mod probe;
pub mod usage;
