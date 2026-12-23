// SPDX-License-Identifier: Apache-2.0

//! Wiring: loads secrets, builds the recorder, the agent-facing listener
//! (LLM proxy, MCP proxy, guard API) and the administration listener
//! (approvals), and runs them until shutdown.

use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use axum::extract::{DefaultBodyLimit, Path, Request, State};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use http::StatusCode;
use rmcp::transport::streamable_http_server::session::local::LocalSessionManager;
use rmcp::transport::streamable_http_server::{StreamableHttpServerConfig, StreamableHttpService};
use serde::Deserialize;
use serde_json::json;
use subtle::ConstantTimeEq;
use tokio::net::TcpListener;
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;

use crate::approval::{Approvals, DecideError, Webhook};
use crate::config::{Config, Limits};
use crate::error::ConfigError;
use crate::llm::UpstreamRt;
use crate::mcp::guard::{Finished, McpGuard};
use crate::mcp::proxy::{Guard, McpProxy, Upstream, UpstreamSpec};
use crate::mcp::remote::{CallRequest, ResultRequest, CALL_PATH, RESULT_PATH};
use crate::policy::PolicyFile;
use crate::ratelimit::RateLimiter;
use crate::recorder::Recorder;
use crate::redact::Redactor;
use crate::secret::Secret;
use crate::token::{extract_token, AgentIdentity, TokenAuthority, TokenError};

/// Shared state of the handlers.
pub struct AppState {
    /// Evidence recorder.
    pub rec: Arc<Recorder>,
    /// Agent token verifier.
    pub tokens: Arc<TokenAuthority>,
    /// Administration token.
    pub admin_token: Secret,
    /// Model upstreams by name.
    pub upstreams: HashMap<String, Arc<UpstreamRt>>,
    /// Limits.
    pub limits: Limits,
    /// Per-agent rate limiter.
    pub rate: RateLimiter,
    /// Global concurrency limit.
    pub concurrency: Arc<Semaphore>,
    /// HTTP client for model upstreams.
    pub http: reqwest::Client,
    /// MCP guard.
    pub guard: Arc<McpGuard>,
    /// Pending approvals.
    pub approvals: Arc<Approvals>,
    /// OTLP trace receiver.
    pub otlp: Arc<crate::otlp::Receiver>,
}

impl std::fmt::Debug for AppState {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AppState").finish_non_exhaustive()
    }
}

/// A JSON error body in the shape used by OpenAI and Anthropic SDKs.
pub fn error_response(status: StatusCode, message: &str) -> Response {
    let body = json!({
        "type": "error",
        "error": {"type": "undenia_gateway_error", "message": message}
    });
    (status, Json(body)).into_response()
}

/// Installs the process-wide TLS crypto provider (aws-lc-rs, with hybrid
/// post-quantum key exchange preferred). Idempotent.
pub fn init_crypto() {
    let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();
}

/// Everything needed to run, built from a configuration.
pub struct Gateway {
    /// Shared state.
    pub state: Arc<AppState>,
    /// Agent-facing router.
    pub agent_router: Router,
    /// Administration router.
    pub admin_router: Router,
    /// Configuration.
    pub cfg: Config,
    /// Cancelled at shutdown.
    pub stop: CancellationToken,
}

impl std::fmt::Debug for Gateway {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Gateway").finish_non_exhaustive()
    }
}

/// Errors at startup.
#[derive(Debug, thiserror::Error)]
pub enum StartError {
    /// Configuration or secret problem.
    #[error(transparent)]
    Config(#[from] ConfigError),
    /// Recorder problem.
    #[error("recorder: {0}")]
    Record(#[from] crate::error::RecordError),
    /// Network problem.
    #[error("network: {0}")]
    Io(#[from] std::io::Error),
    /// HTTP client problem.
    #[error("http client: {0}")]
    Http(String),
}

impl Gateway {
    /// Loads secrets and builds the gateway. Nothing is listening yet.
    pub fn build(cfg: Config) -> Result<Self, StartError> {
        init_crypto();
        let signing_key = cfg.identity.signing_key.load_key32()?;
        let token_key = cfg.auth.token_key.load_key32()?;
        let previous = match &cfg.auth.previous_token_key {
            Some(r) => Some(r.load_key32()?),
            None => None,
        };
        let admin_token = cfg.admin.token.load()?;
        if admin_token.expose().len() < 32 {
            return Err(ConfigError::Secret {
                name: cfg.admin.token.name(),
                reason: "must be at least 32 characters",
            }
            .into());
        }
        let body_key = match (&cfg.recording.body_key, cfg.recording.store_bodies) {
            (Some(r), true) => Some(r.load_key32()?),
            _ => None,
        };

        let mut upstreams = HashMap::new();
        let mut literals = Vec::new();
        for u in &cfg.upstreams {
            let key = match &u.api_key {
                Some(r) => Some(r.load()?),
                None => None,
            };
            if let Some(k) = &key {
                literals.push(k.expose().as_bytes().to_vec());
            }
            let provider = u
                .provider
                .clone()
                .unwrap_or_else(|| u.kind.as_str().to_owned());
            upstreams.insert(
                u.name.clone(),
                Arc::new(UpstreamRt {
                    cfg: u.clone(),
                    key,
                    provider,
                }),
            );
        }
        let mut mcp_upstreams = Vec::new();
        for s in &cfg.mcp.servers {
            let bearer = match &s.bearer {
                Some(r) => {
                    let b = r.load()?;
                    literals.push(b.expose().as_bytes().to_vec());
                    Some(b)
                }
                None => None,
            };
            mcp_upstreams.push((s.name.clone(), s.url.clone(), bearer));
        }
        literals.push(admin_token.expose().as_bytes().to_vec());

        let redactor = Redactor::new(&cfg.recording.redaction, literals)?;
        let rec = Recorder::open(
            &cfg.data_dir,
            signing_key,
            cfg.recording.clone(),
            body_key,
            redactor,
        )?;

        let webhook = match &cfg.approvals.webhook {
            Some(w) => Some(
                Webhook::new(w.url.clone(), w.secret.load()?)
                    .map_err(|e| StartError::Http(e.to_string()))?,
            ),
            None => None,
        };
        let approvals = Approvals::new(
            Duration::from_secs(cfg.approvals.timeout_secs),
            cfg.approvals.max_pending,
            webhook,
        );
        let policy = Arc::new(cfg.mcp.policy.clone().unwrap_or_default());
        let guard = Arc::new(McpGuard::new(rec.clone(), policy, approvals.clone()));

        let http = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(cfg.limits.connect_timeout_secs))
            .redirect(reqwest::redirect::Policy::none())
            .pool_idle_timeout(Duration::from_secs(90))
            .build()
            .map_err(|e| StartError::Http(e.to_string()))?;

        let state = Arc::new(AppState {
            rec,
            tokens: Arc::new(TokenAuthority::new(
                token_key,
                previous,
                cfg.auth.max_token_ttl_secs,
            )),
            admin_token,
            upstreams,
            limits: cfg.limits.clone(),
            rate: RateLimiter::new(cfg.limits.requests_per_minute, cfg.limits.burst),
            concurrency: Arc::new(Semaphore::new(cfg.limits.max_concurrent_requests)),
            http,
            guard,
            approvals,
            otlp: Arc::new(crate::otlp::Receiver::new(cfg.otlp.clone())),
        });
        let stop = CancellationToken::new();

        let mut agent_router = Router::new()
            .route(CALL_PATH, post(mcp_call))
            .route(RESULT_PATH, post(mcp_result))
            .route("/v1/declared", post(declared_events))
            .route(crate::otlp::PATH, post(crate::otlp::handle))
            .route(crate::otlp::LOGS_PATH, post(crate::otlp::handle_logs))
            .route(crate::otlp::METRICS_PATH, post(crate::otlp::handle_metrics))
            .route(crate::otlp::PATH_V1, post(crate::otlp::handle))
            .route(crate::otlp::LOGS_PATH_V1, post(crate::otlp::handle_logs))
            .route(
                crate::otlp::METRICS_PATH_V1,
                post(crate::otlp::handle_metrics),
            );
        let allowed_hosts = if cfg.mcp.allowed_hosts.is_empty() {
            vec![
                "localhost".to_owned(),
                "127.0.0.1".to_owned(),
                "::1".to_owned(),
            ]
        } else {
            cfg.mcp.allowed_hosts.clone()
        };
        for (name, url, bearer) in mcp_upstreams {
            let upstream = Upstream::new(UpstreamSpec::Http { url, bearer });
            let guard = state.guard.clone();
            let server = name.clone();
            let config = StreamableHttpServerConfig::default()
                .with_cancellation_token(stop.child_token())
                .with_max_request_body_bytes(cfg.limits.max_request_bytes)
                .with_allowed_hosts(allowed_hosts.clone());
            let service: StreamableHttpService<McpProxy, LocalSessionManager> =
                StreamableHttpService::new(
                    move || {
                        Ok(McpProxy::new(
                            server.clone(),
                            upstream.clone(),
                            Guard::Local(guard.clone()),
                            None,
                        ))
                    },
                    Default::default(),
                    config,
                );
            agent_router = agent_router.route_service(&format!("/mcp/{name}"), service);
        }
        let agent_router = agent_router
            .fallback(crate::llm::handle)
            .layer(middleware::from_fn_with_state(state.clone(), agent_auth))
            .layer(DefaultBodyLimit::max(cfg.limits.max_request_bytes))
            .route("/healthz", get(healthz))
            .route("/readyz", get(readyz))
            .with_state(state.clone());

        let admin_router = Router::new()
            .route("/v1/approvals", get(list_approvals))
            .route("/v1/approvals/{id}", post(decide_approval))
            .route("/v1/identity", get(identity))
            .layer(middleware::from_fn_with_state(state.clone(), admin_auth))
            .layer(DefaultBodyLimit::max(64 * 1024))
            .route("/healthz", get(healthz))
            .route("/readyz", get(readyz))
            .with_state(state.clone());

        Ok(Self {
            state,
            agent_router,
            admin_router,
            cfg,
            stop,
        })
    }

    /// Serves both listeners until `stop` is cancelled, then records the stop,
    /// signs a final checkpoint and flushes the sink.
    pub async fn run(
        self,
        agent_listener: TcpListener,
        admin_listener: TcpListener,
    ) -> Result<(), StartError> {
        self.run_with_grpc(agent_listener, admin_listener, None)
            .await
    }

    /// Like [`Self::run`], also serving the OTLP/gRPC listener
    /// (`otlp.grpc_listen`) when one is given.
    pub async fn run_with_grpc(
        self,
        agent_listener: TcpListener,
        admin_listener: TcpListener,
        grpc_listener: Option<TcpListener>,
    ) -> Result<(), StartError> {
        let rec = self.state.rec.clone();
        rec.record_started()?;
        let sink_stop = CancellationToken::new();
        let sender = tokio::spawn(crate::sink::run(
            rec.clone(),
            self.cfg.sink.clone(),
            sink_stop.clone(),
        ));
        let ticker = tokio::spawn(crate::sink::run_ticker(
            rec.clone(),
            Duration::from_secs(self.cfg.recording.checkpoint_every_secs),
            self.stop.clone(),
        ));

        let stop_a = self.stop.clone();
        let agent = axum::serve(
            agent_listener,
            self.agent_router
                .into_make_service_with_connect_info::<SocketAddr>(),
        )
        .with_graceful_shutdown(async move { stop_a.cancelled().await });
        let stop_b = self.stop.clone();
        let admin = axum::serve(admin_listener, self.admin_router)
            .with_graceful_shutdown(async move { stop_b.cancelled().await });
        let flusher = tokio::spawn(crate::otlp::run_flusher(
            self.state.clone(),
            self.stop.clone(),
        ));
        let stop_c = self.stop.clone();
        let grpc_router = crate::otlp::grpc::router(self.state.clone());
        let grpc = async move {
            match grpc_listener {
                Some(l) => {
                    axum::serve(l, grpc_router)
                        .with_graceful_shutdown(async move { stop_c.cancelled().await })
                        .await
                }
                None => Ok(()),
            }
        };
        let (a, b, c) = tokio::join!(agent, admin, grpc);
        a?;
        b?;
        c?;
        // Spans held for their log records are recorded before the stop.
        let _ = flusher.await;

        let _ = ticker.await;
        // Wait (bounded) for deferred records such as stream responses, so
        // that no evidence is lost between the last request and the stop.
        let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
        while rec.pending() > 0 && tokio::time::Instant::now() < deadline {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        if rec.pending() > 0 {
            tracing::error!(
                pending = rec.pending(),
                "stopping with records still in flight"
            );
        }
        if let Err(e) = rec.shutdown() {
            tracing::error!(error = %e, "final checkpoint failed");
        }
        // Give the sink a few seconds to flush the final lines.
        let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
        while rec.queued() > 0 && tokio::time::Instant::now() < deadline {
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        sink_stop.cancel();
        let _ = sender.await;
        Ok(())
    }
}

async fn healthz() -> &'static str {
    "ok"
}

/// Ready when the recorder accepts events (no evidence, no traffic).
async fn readyz(State(st): State<Arc<AppState>>) -> Response {
    if st.rec.is_open() {
        (StatusCode::OK, "ready").into_response()
    } else {
        error_response(StatusCode::SERVICE_UNAVAILABLE, "recorder closed")
    }
}

/// Records events declared by the SDKs, attributed to the token's agent.
async fn declared_events(
    State(st): State<Arc<AppState>>,
    axum::Extension(agent): axum::Extension<AgentIdentity>,
    body: axum::body::Bytes,
) -> Response {
    let events = match crate::declared::parse_batch(&body) {
        Ok(v) => v,
        Err(m) => return error_response(StatusCode::BAD_REQUEST, &m),
    };
    let rec = st.rec.clone();
    let n = events.len();
    let ag = undenia_format::Agent::new(agent.id.clone(), agent.name.clone());
    let res = tokio::task::spawn_blocking(move || {
        for e in events {
            rec.record(e.kind, &ag, e.data)?;
        }
        Ok::<(), crate::error::RecordError>(())
    })
    .await;
    match res {
        Ok(Ok(())) => (StatusCode::ACCEPTED, Json(json!({ "accepted": n }))).into_response(),
        _ => error_response(StatusCode::SERVICE_UNAVAILABLE, "recording unavailable"),
    }
}

/// Authenticates agents with gateway tokens and applies the rate limit.
async fn agent_auth(State(st): State<Arc<AppState>>, mut req: Request, next: Next) -> Response {
    let token = extract_token(req.headers()).unwrap_or("");
    let id = match st.tokens.verify(token, crate::util::now_secs()) {
        Ok(id) => id,
        Err(e) => {
            let msg = match e {
                TokenError::Missing => "missing gateway token",
                TokenError::Expired => "expired gateway token",
                _ => "invalid gateway token",
            };
            return error_response(StatusCode::UNAUTHORIZED, msg);
        }
    };
    if !st.rate.check(&id.id) {
        let mut r = error_response(StatusCode::TOO_MANY_REQUESTS, "rate limit exceeded");
        r.headers_mut().insert(
            http::header::RETRY_AFTER,
            http::HeaderValue::from_static("1"),
        );
        return r;
    }
    req.extensions_mut().insert(id);
    next.run(req).await
}

/// Authenticates the administration API with a constant-time comparison.
async fn admin_auth(State(st): State<Arc<AppState>>, req: Request, next: Next) -> Response {
    let presented = req
        .headers()
        .get(http::header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .unwrap_or("");
    let expected = st.admin_token.expose().as_bytes();
    let ok = presented.len() == expected.len() && bool::from(presented.as_bytes().ct_eq(expected));
    if !ok {
        return error_response(StatusCode::UNAUTHORIZED, "invalid admin token");
    }
    next.run(req).await
}

async fn mcp_call(
    State(st): State<Arc<AppState>>,
    axum::Extension(agent): axum::Extension<AgentIdentity>,
    body: axum::body::Bytes,
) -> Response {
    let req: CallRequest = match serde_json::from_slice(&body) {
        Ok(r) => r,
        Err(_) => return error_response(StatusCode::BAD_REQUEST, "invalid body"),
    };
    if !crate::config::is_valid_name(&req.server) {
        return error_response(StatusCode::BAD_REQUEST, "invalid server name");
    }
    match st
        .guard
        .before_call(&agent, &req.server, &req.tool, &req.arguments)
        .await
    {
        Ok(t) => Json(t).into_response(),
        Err(e) => {
            tracing::error!(error = %e, "cannot record MCP call");
            error_response(StatusCode::SERVICE_UNAVAILABLE, "recording unavailable")
        }
    }
}

async fn mcp_result(
    State(st): State<Arc<AppState>>,
    axum::Extension(agent): axum::Extension<AgentIdentity>,
    body: axum::body::Bytes,
) -> Response {
    let req: ResultRequest = match serde_json::from_slice(&body) {
        Ok(r) => r,
        Err(_) => return error_response(StatusCode::BAD_REQUEST, "invalid body"),
    };
    if !crate::config::is_valid_name(&req.server) || req.ticket.call_id.len() > 64 {
        return error_response(StatusCode::BAD_REQUEST, "invalid server name");
    }
    match st.guard.after_call(
        &agent,
        &req.server,
        &req.tool,
        &req.ticket,
        Finished {
            result: &req.result,
            status: req.status,
            started: None,
        },
    ) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => {
            tracing::error!(error = %e, "cannot record MCP result");
            error_response(StatusCode::SERVICE_UNAVAILABLE, "recording unavailable")
        }
    }
}

async fn list_approvals(State(st): State<Arc<AppState>>) -> Response {
    Json(json!({ "approvals": st.approvals.list() })).into_response()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DecisionBody {
    decision: String,
    approver: String,
    #[serde(default)]
    reason: String,
}

async fn decide_approval(
    State(st): State<Arc<AppState>>,
    Path(id): Path<String>,
    body: axum::body::Bytes,
) -> Response {
    let Ok(b) = serde_json::from_slice::<DecisionBody>(&body) else {
        return error_response(StatusCode::BAD_REQUEST, "invalid body");
    };
    let approve = match b.decision.as_str() {
        "approve" | "approved" => true,
        "deny" | "denied" => false,
        _ => return error_response(StatusCode::BAD_REQUEST, "decision must be approve or deny"),
    };
    match st.approvals.decide(&id, approve, &b.approver, &b.reason) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(DecideError::NotFound) => {
            error_response(StatusCode::NOT_FOUND, "no such pending approval")
        }
        Err(DecideError::Invalid) => {
            error_response(StatusCode::BAD_REQUEST, "invalid approver or reason")
        }
    }
}

async fn identity(State(st): State<Arc<AppState>>) -> Response {
    Json(json!({
        "sensor": st.rec.sensor().to_string(),
        "public_key": st.rec.public_key().to_b64(),
    }))
    .into_response()
}

/// Loads the policy for `check-config`.
pub fn effective_policy(cfg: &Config) -> PolicyFile {
    cfg.mcp.policy.clone().unwrap_or_default()
}
