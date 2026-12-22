// SPDX-License-Identifier: Apache-2.0

//! Human approvals: a call held by `require_approval` waits here until an
//! approver decides through the administration API, or until the timeout,
//! which denies it (fail closed).

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use hmac::{Hmac, KeyInit, Mac};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::Sha256;
use tokio::sync::oneshot;

use crate::secret::Secret;

/// Longest approver name.
pub const MAX_APPROVER_BYTES: usize = 256;
/// Longest reason.
pub const MAX_REASON_BYTES: usize = 1024;

/// Outcome of an approval request.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    /// Approved by a human.
    Approved,
    /// Denied by a human.
    Denied,
    /// No decision in time: denied.
    TimedOut,
    /// Too many pending approvals: denied at once.
    Overloaded,
}

impl Decision {
    /// Name recorded in events.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Approved => "approved",
            Self::Denied => "denied",
            Self::TimedOut => "timeout_denied",
            Self::Overloaded => "overload_denied",
        }
    }

    /// Whether the call may proceed.
    pub fn allows(self) -> bool {
        matches!(self, Self::Approved)
    }
}

/// A decision and who made it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Verdict {
    /// Outcome.
    pub decision: Decision,
    /// Approver identity as reported by the administration client, or
    /// `undenia-gateway` for automatic denials.
    pub approver: String,
    /// Optional reason.
    pub reason: String,
}

/// What an approver sees.
#[derive(Clone, Debug, Serialize)]
pub struct PendingView {
    /// Approval request identifier.
    pub request_id: String,
    /// Action, for example `mcp:github/delete_repo`.
    pub action: String,
    /// Agent identifier.
    pub agent: String,
    /// MCP server.
    pub server: String,
    /// Tool.
    pub tool: String,
    /// Redacted arguments, possibly truncated.
    pub arguments: Value,
    /// SHA-256 of the recorded (redacted) arguments.
    pub args_sha256: String,
    /// Expiry (Unix seconds).
    pub expires_at: u64,
}

struct Pending {
    view: PendingView,
    tx: oneshot::Sender<Verdict>,
}

/// Errors of the decision API.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum DecideError {
    /// No such pending request (unknown, decided or expired).
    #[error("no pending approval with this id")]
    NotFound,
    /// Invalid approver or reason.
    #[error("invalid approver or reason")]
    Invalid,
}

/// Registry of pending approvals.
pub struct Approvals {
    pending: Mutex<HashMap<String, Pending>>,
    timeout: Duration,
    max_pending: usize,
    webhook: Option<Webhook>,
}

impl std::fmt::Debug for Approvals {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Approvals")
            .field("timeout", &self.timeout)
            .finish()
    }
}

/// Webhook notifier.
pub struct Webhook {
    url: String,
    secret: Secret,
    client: reqwest::Client,
}

impl Webhook {
    /// Builds a notifier.
    pub fn new(url: String, secret: Secret) -> Result<Self, reqwest::Error> {
        let client = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(5))
            .timeout(Duration::from_secs(10))
            .redirect(reqwest::redirect::Policy::none())
            .build()?;
        Ok(Self {
            url,
            secret,
            client,
        })
    }

    /// `sha256=<hex>` HMAC of `<timestamp>.<body>`.
    pub fn signature(secret: &[u8], timestamp: u64, body: &[u8]) -> String {
        let mut m = match Hmac::<Sha256>::new_from_slice(secret) {
            Ok(m) => m,
            Err(_) => return String::new(),
        };
        m.update(timestamp.to_string().as_bytes());
        m.update(b".");
        m.update(body);
        format!("sha256={}", crate::blob::hex(&m.finalize().into_bytes()))
    }

    async fn notify(&self, view: &PendingView) {
        let body = match serde_json::to_vec(&serde_json::json!({
            "type": "approval.requested",
            "approval": view,
        })) {
            Ok(b) => b,
            Err(_) => return,
        };
        let ts = crate::util::now_secs();
        let sig = Self::signature(self.secret.expose().as_bytes(), ts, &body);
        let res = self
            .client
            .post(&self.url)
            .header(http::header::CONTENT_TYPE, "application/json")
            .header("x-undenia-timestamp", ts.to_string())
            .header("x-undenia-signature", sig)
            .body(body)
            .send()
            .await;
        match res {
            Ok(r) if r.status().is_success() => {}
            Ok(r) => tracing::warn!(status = r.status().as_u16(), "approval webhook refused"),
            Err(e) => tracing::warn!(error = %e.without_url(), "approval webhook failed"),
        }
    }
}

impl Approvals {
    /// A registry with the given timeout.
    pub fn new(timeout: Duration, max_pending: usize, webhook: Option<Webhook>) -> Arc<Self> {
        Arc::new(Self {
            pending: Mutex::new(HashMap::new()),
            timeout,
            max_pending,
            webhook,
        })
    }

    /// Timeout applied to each request.
    pub fn timeout(&self) -> Duration {
        self.timeout
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<String, Pending>> {
        self.pending.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Registers a request and waits for its verdict. The request is removed
    /// whatever happens, including when the waiting future is dropped.
    pub async fn wait(&self, view: PendingView) -> Verdict {
        let id = view.request_id.clone();
        let (tx, rx) = oneshot::channel();
        {
            let mut map = self.lock();
            if map.len() >= self.max_pending {
                return auto(Decision::Overloaded);
            }
            map.insert(
                id.clone(),
                Pending {
                    view: view.clone(),
                    tx,
                },
            );
        }
        struct Cleanup<'a>(&'a Approvals, String);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                self.0.lock().remove(&self.1);
            }
        }
        let _cleanup = Cleanup(self, id);
        if let Some(w) = &self.webhook {
            w.notify(&view).await;
        }
        match tokio::time::timeout(self.timeout, rx).await {
            Ok(Ok(v)) => v,
            _ => auto(Decision::TimedOut),
        }
    }

    /// Pending requests, oldest expiry first.
    pub fn list(&self) -> Vec<PendingView> {
        let mut v: Vec<PendingView> = self.lock().values().map(|p| p.view.clone()).collect();
        v.sort_by_key(|p| p.expires_at);
        v
    }

    /// Records a human decision.
    pub fn decide(
        &self,
        request_id: &str,
        approve: bool,
        approver: &str,
        reason: &str,
    ) -> Result<(), DecideError> {
        if approver.is_empty()
            || approver.len() > MAX_APPROVER_BYTES
            || reason.len() > MAX_REASON_BYTES
            || approver.chars().any(char::is_control)
            || reason.chars().any(|c| c.is_control() && c != '\n')
        {
            return Err(DecideError::Invalid);
        }
        let p = self
            .lock()
            .remove(request_id)
            .ok_or(DecideError::NotFound)?;
        let verdict = Verdict {
            decision: if approve {
                Decision::Approved
            } else {
                Decision::Denied
            },
            approver: approver.to_owned(),
            reason: reason.to_owned(),
        };
        p.tx.send(verdict).map_err(|_| DecideError::NotFound)
    }
}

fn auto(decision: Decision) -> Verdict {
    Verdict {
        decision,
        approver: crate::recorder::GATEWAY_AGENT_ID.to_owned(),
        reason: String::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn view(id: &str) -> PendingView {
        PendingView {
            request_id: id.into(),
            action: "mcp:s/t".into(),
            agent: "a".into(),
            server: "s".into(),
            tool: "t".into(),
            arguments: Value::Null,
            args_sha256: String::new(),
            expires_at: 0,
        }
    }

    #[tokio::test]
    async fn approve_flow() {
        let a = Approvals::new(Duration::from_secs(5), 10, None);
        let a2 = a.clone();
        let h = tokio::spawn(async move { a2.wait(view("r1")).await });
        while a.list().is_empty() {
            tokio::task::yield_now().await;
        }
        assert_eq!(
            a.decide("nope", true, "alice", ""),
            Err(DecideError::NotFound)
        );
        assert_eq!(a.decide("r1", true, "", ""), Err(DecideError::Invalid));
        a.decide("r1", true, "alice", "ok").unwrap();
        let v = h.await.unwrap();
        assert_eq!(v.decision, Decision::Approved);
        assert_eq!(v.approver, "alice");
        assert!(a.list().is_empty());
        assert_eq!(
            a.decide("r1", true, "alice", ""),
            Err(DecideError::NotFound)
        );
    }

    #[tokio::test(start_paused = true)]
    async fn timeout_denies() {
        let a = Approvals::new(Duration::from_secs(5), 10, None);
        let v = a.wait(view("r1")).await;
        assert_eq!(v.decision, Decision::TimedOut);
        assert!(!v.decision.allows());
        assert!(a.list().is_empty());
    }

    #[tokio::test]
    async fn overload_denies() {
        let a = Approvals::new(Duration::from_secs(5), 1, None);
        let a2 = a.clone();
        let _h = tokio::spawn(async move { a2.wait(view("r1")).await });
        while a.list().is_empty() {
            tokio::task::yield_now().await;
        }
        assert_eq!(a.wait(view("r2")).await.decision, Decision::Overloaded);
    }

    #[test]
    fn webhook_signature_is_stable() {
        let s = Webhook::signature(b"k", 10, b"{}");
        assert!(s.starts_with("sha256="));
        assert_eq!(s, Webhook::signature(b"k", 10, b"{}"));
        assert_ne!(s, Webhook::signature(b"k", 11, b"{}"));
    }
}
