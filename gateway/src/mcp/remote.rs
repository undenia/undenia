// SPDX-License-Identifier: Apache-2.0

//! Client of the gateway daemon's MCP guard API, used by the stdio wrapper so
//! that one daemon owns the chain, the policy and the approvals.
//!
//! - `POST /_undenia/v1/mcp/call` with [`CallRequest`] returns a
//!   [`super::guard::CallTicket`] (the request may wait for an approval);
//! - `POST /_undenia/v1/mcp/result` with [`ResultRequest`] returns 204.
//!
//! Both require the agent's gateway token. If the daemon cannot be reached,
//! calls are refused (fail closed).

use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use super::guard::{CallStatus, CallTicket};
use crate::secret::Secret;
use crate::token_file::TokenSource;

/// Path of the call endpoint.
pub const CALL_PATH: &str = "/_undenia/v1/mcp/call";
/// Path of the result endpoint.
pub const RESULT_PATH: &str = "/_undenia/v1/mcp/result";

/// Body of a call check.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CallRequest {
    /// MCP server name.
    pub server: String,
    /// Tool name.
    pub tool: String,
    /// Tool arguments.
    #[serde(default)]
    pub arguments: Value,
}

/// Body of a result report.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ResultRequest {
    /// MCP server name.
    pub server: String,
    /// Tool name.
    pub tool: String,
    /// Ticket returned by the call check.
    pub ticket: CallTicket,
    /// Tool result.
    #[serde(default)]
    pub result: Value,
    /// Outcome.
    pub status: CallStatus,
}

/// Errors talking to the daemon.
#[derive(Debug, thiserror::Error)]
pub enum RemoteError {
    /// Network error.
    #[error("gateway unreachable: {0}")]
    Transport(String),
    /// Refused by the daemon.
    #[error("gateway answered {0}")]
    Status(u16),
}

/// HTTP client of the daemon.
pub struct RemoteGuard {
    base: String,
    token: TokenSource,
    client: reqwest::Client,
}

impl std::fmt::Debug for RemoteGuard {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RemoteGuard")
            .field("base", &self.base)
            .finish()
    }
}

impl RemoteGuard {
    /// `base` is the daemon URL, for example `http://127.0.0.1:8787`.
    /// `approval_wait` bounds how long a call check may take.
    pub fn new(base: &str, token: Secret, approval_wait: Duration) -> Result<Self, RemoteError> {
        Self::with_token_source(base, TokenSource::Value(token), approval_wait)
    }

    /// Like [`RemoteGuard::new`], with a token read from `token` before each
    /// request (a token file is read again, so rotation needs no restart).
    pub fn with_token_source(
        base: &str,
        token: TokenSource,
        approval_wait: Duration,
    ) -> Result<Self, RemoteError> {
        let client = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(5))
            .timeout(approval_wait + Duration::from_secs(30))
            .redirect(reqwest::redirect::Policy::none())
            .build()
            .map_err(|e| RemoteError::Transport(e.to_string()))?;
        Ok(Self {
            base: base.trim_end_matches('/').to_owned(),
            token,
            client,
        })
    }

    fn token(&self) -> Result<Secret, RemoteError> {
        self.token
            .load()
            .map_err(|e| RemoteError::Transport(e.to_string()))
    }

    /// Asks the daemon whether a call may proceed.
    pub async fn before_call(
        &self,
        server: &str,
        tool: &str,
        args: &Value,
    ) -> Result<CallTicket, RemoteError> {
        let body = CallRequest {
            server: server.to_owned(),
            tool: tool.to_owned(),
            arguments: args.clone(),
        };
        let r = self
            .client
            .post(format!("{}{CALL_PATH}", self.base))
            .bearer_auth(self.token()?.expose())
            .json(&body)
            .send()
            .await
            .map_err(|e| RemoteError::Transport(e.without_url().to_string()))?;
        if !r.status().is_success() {
            return Err(RemoteError::Status(r.status().as_u16()));
        }
        let bytes = r
            .bytes()
            .await
            .map_err(|e| RemoteError::Transport(e.without_url().to_string()))?;
        if bytes.len() > 64 * 1024 {
            return Err(RemoteError::Transport("response too large".into()));
        }
        serde_json::from_slice(&bytes).map_err(|e| RemoteError::Transport(e.to_string()))
    }

    /// Reports a call's result.
    pub async fn after_call(
        &self,
        server: &str,
        tool: &str,
        ticket: &CallTicket,
        result: &Value,
        status: CallStatus,
    ) -> Result<(), RemoteError> {
        let body = ResultRequest {
            server: server.to_owned(),
            tool: tool.to_owned(),
            ticket: ticket.clone(),
            result: result.clone(),
            status,
        };
        let r = self
            .client
            .post(format!("{}{RESULT_PATH}", self.base))
            .bearer_auth(self.token()?.expose())
            .json(&body)
            .send()
            .await
            .map_err(|e| RemoteError::Transport(e.without_url().to_string()))?;
        if r.status().is_success() {
            Ok(())
        } else {
            Err(RemoteError::Status(r.status().as_u16()))
        }
    }
}
