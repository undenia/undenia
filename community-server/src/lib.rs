// SPDX-License-Identifier: Apache-2.0

//! Undenia Community server: self-hosted ingestion, verification, detection
//! and dashboard for one organization on one machine.
//!
//! - Ingestion over gRPC (`spec/proto`, TLS 1.3, optional mTLS) and HTTP.
//! - Every batch is verified against the stored chain with
//!   [`undenia_format`] before it is stored; contradicting batches (broken
//!   chain, fork, rollback, bad signature) are rejected and raise an alert.
//! - Append-only SQLite storage, verifiable JSON Lines exports.
//! - Detection rules from `undenia/rules`, alerts, human approvals for the
//!   gateway, local accounts, REST API described in OpenAPI.
//!
//! Multi-tenancy, SSO, qualified (eIDAS) timestamps, long-term WORM storage
//! and billing belong to the hosted platform and are not part of this crate.

#![forbid(unsafe_code)]
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod alerts;
pub mod anchor;
pub mod api;
pub mod app;
pub mod auth;
pub mod config;
pub mod db;
pub mod detection;
pub mod error;
pub mod export;
pub mod grpc;
pub mod ingest;
pub mod net;
pub mod rules;
pub mod state;
pub mod tasks;
pub mod tls;
pub mod util;
pub mod web;
