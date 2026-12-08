// SPDX-License-Identifier: Apache-2.0

//! Policy enforcement and recording around one MCP tool call.

use std::sync::Arc;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use undenia_format::{Agent, Kind};

use crate::approval::{Approvals, PendingView};
use crate::config::is_valid_name;
use crate::error::RecordError;
use crate::policy::{Action, PolicyFile};
use crate::recorder::Recorder;
use crate::token::AgentIdentity;
use crate::util::{new_uuid7, now_secs, sanitize, truncate_utf8};

/// Longest tool name recorded.
pub const MAX_TOOL_BYTES: usize = 128;
/// Largest argument preview shown to approvers.
pub const MAX_PREVIEW_BYTES: usize = 16 * 1024;

/// A call that went through the guard.
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallTicket {
    /// Whether the call may be forwarded.
    pub allowed: bool,
    /// Why it was refused, empty when allowed.
    pub reason: String,
    /// Identifier tying `mcp.call` and `mcp.result` together.
    pub call_id: String,
    /// SHA-256 of the recorded (redacted) arguments.
    pub args_sha256: String,
    /// Policy action applied.
    pub policy: Action,
}

/// Status of a finished call.
#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CallStatus {
    /// The tool returned a result.
    Ok,
    /// The tool returned an error result.
    ToolError,
    /// The upstream server failed or was unreachable.
    UpstreamError,
    /// The server asked for more input (multi-round request).
    InputRequired,
}

impl CallStatus {
    fn as_str(self) -> &'static str {
        match self {
            Self::Ok => "ok",
            Self::ToolError => "tool_error",
            Self::UpstreamError => "upstream_error",
            Self::InputRequired => "input_required",
        }
    }
}

/// How an allowed call ended.
#[derive(Clone, Copy, Debug)]
pub struct Finished<'a> {
    /// Tool result (or error) as JSON.
    pub result: &'a Value,
    /// Outcome.
    pub status: CallStatus,
    /// When the call was forwarded, if known.
    pub started: Option<Instant>,
}

/// Records MCP calls and applies the tool policy.
#[derive(Debug)]
pub struct McpGuard {
    rec: Arc<Recorder>,
    policy: Arc<PolicyFile>,
    approvals: Arc<Approvals>,
}

/// Name recorded for a tool: printable, bounded.
pub fn clean_tool(tool: &str) -> String {
    sanitize(truncate_utf8(tool, MAX_TOOL_BYTES), MAX_TOOL_BYTES)
}

fn agent_of(id: &AgentIdentity) -> Agent {
    Agent::new(id.id.clone(), id.name.clone())
}

impl McpGuard {
    /// A guard recording into `rec`.
    pub fn new(rec: Arc<Recorder>, policy: Arc<PolicyFile>, approvals: Arc<Approvals>) -> Self {
        Self {
            rec,
            policy,
            approvals,
        }
    }

    /// Longest time [`McpGuard::before_call`] may wait for a human.
    pub fn approval_timeout(&self) -> Duration {
        self.approvals.timeout()
    }

    /// Records `mcp.call`, applies the policy and, for `require_approval`,
    /// waits for a decision. Any recording failure is returned as an error and
    /// the caller must refuse the call (fail closed).
    pub async fn before_call(
        &self,
        agent: &AgentIdentity,
        server: &str,
        tool: &str,
        args: &Value,
    ) -> Result<CallTicket, RecordError> {
        let ag = agent_of(agent);
        let call_id = new_uuid7().to_string();
        let tool_rec = clean_tool(tool);
        let args_bytes = serde_json::to_vec(args).unwrap_or_default();
        let args_ref = self.rec.store_body(&args_bytes)?;

        let action = if is_valid_name(server) && tool.len() <= MAX_TOOL_BYTES {
            self.policy.decide(server, tool)
        } else {
            Action::Deny
        };

        let mut data = Map::new();
        data.insert("server".into(), json!(server));
        data.insert("tool".into(), json!(tool_rec));
        data.insert("call_id".into(), json!(call_id));
        args_ref.insert_into(&mut data, "args");
        data.insert("policy".into(), json!(action.as_str()));
        self.rec.record(Kind::McpCall, &ag, data)?;

        let mut ticket = CallTicket {
            allowed: true,
            reason: String::new(),
            call_id: call_id.clone(),
            args_sha256: args_ref.sha256.clone(),
            policy: action,
        };
        match action {
            Action::Allow => {}
            Action::Deny => {
                ticket.allowed = false;
                ticket.reason = "blocked by policy".into();
            }
            Action::RequireApproval => {
                let request_id = new_uuid7().to_string();
                let action_name = format!("mcp:{server}/{tool_rec}");
                let mut d = Map::new();
                d.insert("request_id".into(), json!(request_id));
                d.insert("action".into(), json!(action_name));
                d.insert("approver".into(), json!(""));
                d.insert("decision".into(), json!("pending"));
                d.insert("call_id".into(), json!(call_id));
                d.insert("args_sha256".into(), json!(args_ref.sha256));
                d.insert(
                    "timeout_secs".into(),
                    json!(self.approvals.timeout().as_secs()),
                );
                self.rec.record(Kind::ApprovalRequested, &ag, d)?;

                let preview = self.rec.redactor().redact(&args_bytes).body;
                let arguments = if preview.len() <= MAX_PREVIEW_BYTES {
                    serde_json::from_slice(&preview).unwrap_or(Value::Null)
                } else {
                    Value::String(
                        String::from_utf8_lossy(&preview[..MAX_PREVIEW_BYTES]).into_owned(),
                    )
                };
                let verdict = self
                    .approvals
                    .wait(PendingView {
                        request_id: request_id.clone(),
                        action: action_name.clone(),
                        agent: agent.id.clone(),
                        server: server.to_owned(),
                        tool: tool_rec.clone(),
                        arguments,
                        args_sha256: args_ref.sha256.clone(),
                        expires_at: now_secs() + self.approvals.timeout().as_secs(),
                    })
                    .await;

                let mut d = Map::new();
                d.insert("request_id".into(), json!(request_id));
                d.insert("action".into(), json!(action_name));
                d.insert("approver".into(), json!(verdict.approver));
                d.insert("decision".into(), json!(verdict.decision.as_str()));
                d.insert("call_id".into(), json!(call_id));
                if !verdict.reason.is_empty() {
                    d.insert("reason".into(), json!(verdict.reason));
                }
                self.rec.record(Kind::ApprovalDecided, &ag, d)?;
                if !verdict.decision.allows() {
                    ticket.allowed = false;
                    ticket.reason = format!("approval {}", verdict.decision.as_str());
                }
            }
        }
        if !ticket.allowed {
            let mut d = Map::new();
            d.insert("server".into(), json!(server));
            d.insert("tool".into(), json!(tool_rec));
            d.insert("call_id".into(), json!(call_id));
            d.insert("args_sha256".into(), json!(args_ref.sha256));
            d.insert("result_sha256".into(), json!(""));
            d.insert("status".into(), json!("blocked"));
            d.insert("reason".into(), json!(ticket.reason));
            self.rec.record(Kind::McpResult, &ag, d)?;
        }
        Ok(ticket)
    }

    /// Records `mcp.result` for an allowed call.
    pub fn after_call(
        &self,
        agent: &AgentIdentity,
        server: &str,
        tool: &str,
        ticket: &CallTicket,
        end: Finished<'_>,
    ) -> Result<(), RecordError> {
        let Finished {
            result,
            status,
            started,
        } = end;
        let bytes = serde_json::to_vec(result).unwrap_or_default();
        let r = self.rec.store_body(&bytes)?;
        let mut d = Map::new();
        d.insert("server".into(), json!(server));
        d.insert("tool".into(), json!(clean_tool(tool)));
        d.insert("call_id".into(), json!(ticket.call_id));
        d.insert("args_sha256".into(), json!(ticket.args_sha256));
        r.insert_into(&mut d, "result");
        d.insert("status".into(), json!(status.as_str()));
        if let Some(s) = started {
            let ms = u64::try_from(s.elapsed().as_millis()).unwrap_or(u64::MAX);
            d.insert(
                "duration_ms".into(),
                json!(ms.min(undenia_format::MAX_SAFE_INTEGER)),
            );
        }
        self.rec.record(Kind::McpResult, &agent_of(agent), d)?;
        Ok(())
    }
}
