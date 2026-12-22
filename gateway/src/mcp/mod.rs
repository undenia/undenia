// SPDX-License-Identifier: Apache-2.0

//! MCP proxy: Streamable HTTP (in the daemon) and stdio wrapper.

pub mod guard;
pub mod proxy;
pub mod remote;

use std::sync::Arc;
use std::time::Duration;

use rmcp::ServiceExt;

use crate::token::AgentIdentity;
use crate::token_file::TokenSource;
use proxy::{Guard, McpProxy, Upstream, UpstreamSpec};
use remote::RemoteGuard;

/// Errors of the stdio wrapper.
#[derive(Debug, thiserror::Error)]
pub enum StdioError {
    /// Invalid arguments.
    #[error("{0}")]
    Invalid(String),
    /// MCP session failure.
    #[error("MCP session failed: {0}")]
    Session(String),
}

/// Runs the stdio wrapper: the agent talks MCP to this process on stdin and
/// stdout, the real server runs as a child process, and every tool call is
/// checked and recorded by the gateway daemon at `gateway_url`.
pub async fn run_stdio(
    server: String,
    gateway_url: String,
    token: TokenSource,
    approval_wait: Duration,
    program: String,
    args: Vec<String>,
) -> Result<(), StdioError> {
    if !crate::config::is_valid_name(&server) {
        return Err(StdioError::Invalid("invalid server name".into()));
    }
    crate::config::validate_url(&gateway_url, "--gateway")
        .map_err(|e| StdioError::Invalid(e.to_string()))?;
    let remote = RemoteGuard::with_token_source(&gateway_url, token, approval_wait)
        .map_err(|e| StdioError::Invalid(e.to_string()))?;
    let upstream = Upstream::new(UpstreamSpec::Command { program, args });
    // The daemon attributes calls to the token's agent; this value is local.
    let agent = AgentIdentity {
        id: "stdio".into(),
        name: String::new(),
        token_id: String::new(),
    };
    let proxy = McpProxy::new(
        server,
        upstream,
        Guard::Remote(Arc::new(remote)),
        Some(agent),
    );
    let running = proxy
        .serve(rmcp::transport::stdio())
        .await
        .map_err(|e| StdioError::Session(e.to_string()))?;
    running
        .waiting()
        .await
        .map_err(|e| StdioError::Session(e.to_string()))?;
    Ok(())
}
