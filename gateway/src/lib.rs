// SPDX-License-Identifier: Apache-2.0

//! Undenia gateway: an LLM and MCP proxy that records every model request and
//! response and every MCP tool call as Undenia evidence (SPEC §6), chained and
//! signed with the gateway's own key, and enforces tool policies (allow, deny,
//! human approval).
//!
//! The agent only holds a short-lived gateway token ([`token`]); the real
//! provider keys stay on the gateway. Bodies are redacted ([`redact`]),
//! hashed, encrypted and stored apart ([`blob`]); events only carry hashes.
//! Applications that export OpenTelemetry GenAI spans can send them to the
//! OTLP/HTTP receiver ([`otlp`]), which records them as declared events.

#![forbid(unsafe_code)]
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

pub mod approval;
pub mod blob;
pub mod config;
pub mod declared;
pub mod error;
pub mod llm;
pub mod mcp;
pub mod mcp_config;
pub mod otlp;
pub mod policy;
pub mod ratelimit;
pub mod recorder;
pub mod redact;
pub mod secret;
pub mod server;
pub mod sink;
pub mod token;
pub mod token_file;
pub mod usage;
pub mod util;
