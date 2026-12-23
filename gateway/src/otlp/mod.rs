// SPDX-License-Identifier: Apache-2.0

//! OTLP receiver (`POST /v1/otlp/traces`, `POST /v1/otlp/logs`, also under
//! `/v1/otlp/v1/`, and the same two services over OTLP/gRPC on
//! `otlp.grpc_listen`; metrics are accepted and dropped on both): turns
//! OpenTelemetry GenAI spans, and the GenAI log events that carry their
//! content, into declared Undenia evidence.
//!
//! Applications and agent frameworks that already export OpenTelemetry
//! traces point their OTLP/HTTP trace exporter at the gateway, with the
//! gateway token in the `Authorization` header. Spans that describe a model
//! call or a tool call become `llm.request` + `llm.response` or `mcp.call` +
//! `mcp.result` events, chained and signed by the gateway like the events of
//! `POST /v1/declared`: attributed to the token's agent, with
//! `data.source = "declared"`, the claimed agent in `declared_agent_id` and
//! `via = {name: <service.name>, version: <service.version>}`.
//!
//! Content (messages, tool arguments and results) is hashed as soon as the
//! request is decoded and never stored, logged or copied; see
//! [`mapping::content_hash`] for the exact hashed form, and [`logs`] for
//! content sent as log events. Design: `design/0002-otel-receiver.md`.

pub mod grpc;
pub mod json;
pub mod logs;
pub mod mapping;
pub mod proto;
pub mod tables;
pub mod value;

use std::collections::HashMap;
use std::io::Read;
use std::net::SocketAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use axum::extract::State;
use axum::response::{IntoResponse, Response};
use bytes::Bytes;
use http::{HeaderMap, HeaderValue, StatusCode};
use prost::Message;
use serde::Deserialize;
use serde_json::json;

use crate::error::ConfigError;
use crate::server::AppState;
use crate::token::AgentIdentity;

/// Route of the trace receiver on the agent listener.
pub const PATH: &str = "/v1/otlp/traces";
/// Route of the logs receiver on the agent listener.
pub const LOGS_PATH: &str = "/v1/otlp/logs";
/// Route of the metrics sink on the agent listener: metrics are accepted
/// and dropped, so that clients exporting every signal to one endpoint
/// (Gemini CLI) get no error.
pub const METRICS_PATH: &str = "/v1/otlp/metrics";
/// The same three routes in the layout of an OTLP/HTTP exporter given only
/// a base endpoint (`<base>/v1/traces`...), with `/v1/otlp` as the base.
pub const PATH_V1: &str = "/v1/otlp/v1/traces";
/// See [`PATH_V1`].
pub const LOGS_PATH_V1: &str = "/v1/otlp/v1/logs";
/// See [`PATH_V1`].
pub const METRICS_PATH_V1: &str = "/v1/otlp/v1/metrics";

/// An OTLP signal the receiver accepts.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Signal {
    /// `ExportTraceServiceRequest`.
    Traces,
    /// `ExportLogsServiceRequest`.
    Logs,
    /// `ExportMetricsServiceRequest`: authenticated, then dropped without
    /// being decoded (metrics hold no evidence).
    Metrics,
}

/// What to do with spans that carry content (prompts, messages, tool
/// arguments or results) in clear.
#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum ContentPolicy {
    /// Hash the content at reception and drop the clear text (default).
    #[default]
    Hash,
    /// Refuse such spans (counted in `rejected_spans`): use it when content
    /// must never reach the gateway, with content capture off in the
    /// instrumentations.
    Reject,
}

/// `otlp` section of the configuration.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct OtlpConfig {
    /// Whether the route is served.
    pub enabled: bool,
    /// Largest request body as received (compressed or not).
    pub max_body_bytes: usize,
    /// Largest request body once decompressed.
    pub max_decompressed_bytes: usize,
    /// Most spans in one request.
    pub max_spans_per_request: usize,
    /// Spans accepted per minute and per agent (token bucket, one minute of
    /// burst). Beyond it, the exporter gets `429` and retries later.
    pub spans_per_minute: u32,
    /// Spans remembered to skip retries and wrapper spans.
    pub remembered_spans: usize,
    /// Spans with content in clear.
    pub content: ContentPolicy,
    /// Address of the OTLP/gRPC listener (traces and logs services), off
    /// when unset. Same token authentication as the HTTP routes.
    pub grpc_listen: Option<SocketAddr>,
    /// Most log record digests waiting for their span.
    pub logs_buffer: usize,
    /// How long a log record digest waits for its span.
    pub logs_ttl_secs: u64,
    /// How long a model-call or tool-call span without content waits for
    /// its log records, when its token sends logs (0: never waits).
    pub logs_wait_ms: u64,
    /// Most spans waiting for their log records.
    pub max_held_spans: usize,
}

impl Default for OtlpConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            max_body_bytes: 4 << 20,
            max_decompressed_bytes: 16 << 20,
            max_spans_per_request: 10_000,
            spans_per_minute: 60_000,
            remembered_spans: 100_000,
            content: ContentPolicy::Hash,
            grpc_listen: None,
            logs_buffer: 100_000,
            logs_ttl_secs: 60,
            logs_wait_ms: 2_000,
            max_held_spans: 10_000,
        }
    }
}

impl OtlpConfig {
    /// Checks every value.
    pub fn validate(&self) -> Result<(), ConfigError> {
        let check = |name: &str, v: u64, lo: u64, hi: u64| {
            if (lo..=hi).contains(&v) {
                Ok(())
            } else {
                Err(ConfigError::invalid(format!(
                    "otlp.{name} must be between {lo} and {hi}"
                )))
            }
        };
        check(
            "max_body_bytes",
            self.max_body_bytes as u64,
            1024,
            256 << 20,
        )?;
        check(
            "max_decompressed_bytes",
            self.max_decompressed_bytes as u64,
            self.max_body_bytes as u64,
            1 << 30,
        )?;
        check(
            "max_spans_per_request",
            self.max_spans_per_request as u64,
            1,
            1_000_000,
        )?;
        check(
            "spans_per_minute",
            u64::from(self.spans_per_minute),
            self.max_spans_per_request as u64,
            100_000_000,
        )?;
        check(
            "remembered_spans",
            self.remembered_spans as u64,
            1_000,
            10_000_000,
        )?;
        check("logs_buffer", self.logs_buffer as u64, 100, 10_000_000)?;
        check("logs_ttl_secs", self.logs_ttl_secs, 1, 3_600)?;
        check(
            "logs_wait_ms",
            self.logs_wait_ms,
            0,
            (self.logs_ttl_secs * 1_000).min(60_000),
        )?;
        check("max_held_spans", self.max_held_spans as u64, 1, 1_000_000)?;
        Ok(())
    }
}

/// Counters of the receiver.
#[derive(Debug, Default)]
pub struct Stats {
    /// Requests accepted (decoded).
    pub requests: AtomicU64,
    /// Requests refused (malformed, too large, unsupported, rate limited).
    pub refused: AtomicU64,
    /// Spans received.
    pub spans: AtomicU64,
    /// Spans recorded as events.
    pub recorded_spans: AtomicU64,
    /// Events recorded.
    pub events: AtomicU64,
    /// Spans refused (invalid identifiers or content refused).
    pub rejected_spans: AtomicU64,
    /// Spans with no GenAI meaning.
    pub ignored_spans: AtomicU64,
    /// Wrapper spans skipped.
    pub nested_spans: AtomicU64,
    /// Retried spans skipped.
    pub duplicate_spans: AtomicU64,
    /// Recording failures.
    pub errors: AtomicU64,
    /// Logs requests accepted.
    pub log_requests: AtomicU64,
    /// Log records received.
    pub log_records: AtomicU64,
    /// GenAI log records reduced to digests.
    pub log_records_buffered: AtomicU64,
    /// Log records with no GenAI content or no span.
    pub log_records_ignored: AtomicU64,
    /// Log records refused (`otlp.content: reject`).
    pub log_records_rejected: AtomicU64,
    /// Log record digests folded into an event.
    pub log_records_attached: AtomicU64,
    /// Spans held while waiting for their log records.
    pub held_spans: AtomicU64,
    /// Metrics requests accepted and dropped.
    pub metric_requests: AtomicU64,
}

fn add(c: &AtomicU64, n: usize) {
    c.fetch_add(n as u64, Ordering::Relaxed);
}

/// Per-agent span budget (token bucket weighted by spans).
#[derive(Debug)]
struct Budget {
    per_sec: f64,
    cap: f64,
    buckets: Mutex<HashMap<String, (f64, Instant)>>,
}

impl Budget {
    fn new(per_minute: u32) -> Self {
        Self {
            per_sec: f64::from(per_minute) / 60.0,
            cap: f64::from(per_minute.max(1)),
            buckets: Mutex::new(HashMap::new()),
        }
    }

    fn take(&self, agent: &str, n: usize, now: Instant) -> bool {
        let mut m = self.buckets.lock().unwrap_or_else(|e| e.into_inner());
        if m.len() >= crate::ratelimit::MAX_KEYS && !m.contains_key(agent) {
            let full_after = self.cap / self.per_sec.max(f64::MIN_POSITIVE);
            m.retain(|_, (_, last)| now.duration_since(*last).as_secs_f64() < full_after);
            if m.len() >= crate::ratelimit::MAX_KEYS {
                return false;
            }
        }
        let b = m.entry(agent.to_owned()).or_insert((self.cap, now));
        let elapsed = now.saturating_duration_since(b.1).as_secs_f64();
        b.0 = (b.0 + elapsed * self.per_sec).min(self.cap);
        b.1 = now;
        #[allow(clippy::cast_precision_loss)]
        let need = n as f64;
        if b.0 >= need {
            b.0 -= need;
            true
        } else {
            false
        }
    }
}

/// State of the receiver.
#[derive(Debug)]
pub struct Receiver {
    cfg: OtlpConfig,
    budget: Budget,
    memory: Mutex<mapping::Memory>,
    logs: Mutex<logs::LogState>,
    /// Counters.
    pub stats: Stats,
}

impl Receiver {
    /// A receiver for `cfg`.
    pub fn new(cfg: OtlpConfig) -> Self {
        Self {
            budget: Budget::new(cfg.spans_per_minute),
            memory: Mutex::new(mapping::Memory::new(cfg.remembered_spans)),
            logs: Mutex::new(logs::LogState::new(
                cfg.logs_buffer,
                Duration::from_secs(cfg.logs_ttl_secs),
                cfg.max_held_spans,
                Duration::from_millis(cfg.logs_wait_ms),
            )),
            stats: Stats::default(),
            cfg,
        }
    }

    /// Log record digests waiting for their span, and spans held.
    pub fn pending_logs(&self) -> (usize, usize) {
        let l = self.logs();
        (l.buffer.len(), l.held.len())
    }

    fn logs(&self) -> std::sync::MutexGuard<'_, logs::LogState> {
        self.logs.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// The configuration.
    pub fn config(&self) -> &OtlpConfig {
        &self.cfg
    }

    fn memory(&self) -> std::sync::MutexGuard<'_, mapping::Memory> {
        self.memory.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// Body encoding of a request.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Encoding {
    /// `application/x-protobuf`.
    Protobuf,
    /// `application/json`.
    Json,
}

impl Encoding {
    /// From the `Content-Type` header.
    pub fn from_headers(h: &HeaderMap) -> Option<Self> {
        let ct = h.get(http::header::CONTENT_TYPE)?.to_str().ok()?;
        let base = ct.split(';').next()?.trim().to_ascii_lowercase();
        match base.as_str() {
            "application/x-protobuf" | "application/protobuf" => Some(Self::Protobuf),
            "application/json" => Some(Self::Json),
            _ => None,
        }
    }

    fn content_type(self) -> &'static str {
        match self {
            Self::Protobuf => "application/x-protobuf",
            Self::Json => "application/json",
        }
    }
}

/// Why a request is refused.
#[derive(Debug, PartialEq, Eq)]
pub enum Refusal {
    /// 400.
    Bad(String),
    /// 413.
    TooLarge,
    /// 415.
    Unsupported(&'static str),
    /// 429.
    RateLimited,
    /// 503.
    Unavailable,
}

/// Decompresses (`gzip` or none) and decodes a trace request body.
pub fn decode_body(
    body: &[u8],
    encoding: Encoding,
    content_encoding: Option<&str>,
    max_decompressed: usize,
) -> Result<proto::ExportTraceServiceRequest, Refusal> {
    let raw = decompress(body, content_encoding, max_decompressed)?;
    match encoding {
        Encoding::Protobuf => proto::ExportTraceServiceRequest::decode(raw.as_ref())
            .map_err(|_| Refusal::Bad("body is not a valid OTLP protobuf message".into())),
        Encoding::Json => json::decode(&raw).map_err(Refusal::Bad),
    }
}

/// Decompresses (`gzip` or none) and decodes a logs request body.
pub fn decode_logs_body(
    body: &[u8],
    encoding: Encoding,
    content_encoding: Option<&str>,
    max_decompressed: usize,
) -> Result<proto::ExportLogsServiceRequest, Refusal> {
    let raw = decompress(body, content_encoding, max_decompressed)?;
    match encoding {
        Encoding::Protobuf => proto::ExportLogsServiceRequest::decode(raw.as_ref())
            .map_err(|_| Refusal::Bad("body is not a valid OTLP protobuf message".into())),
        Encoding::Json => json::decode_logs(&raw).map_err(Refusal::Bad),
    }
}

fn decompress<'a>(
    body: &'a [u8],
    content_encoding: Option<&str>,
    max_decompressed: usize,
) -> Result<std::borrow::Cow<'a, [u8]>, Refusal> {
    let raw: std::borrow::Cow<'_, [u8]> = match content_encoding
        .map(|s| s.trim().to_ascii_lowercase())
        .as_deref()
    {
        None | Some("" | "identity") => std::borrow::Cow::Borrowed(body),
        Some("gzip" | "x-gzip") => {
            let mut out = Vec::new();
            let limit = u64::try_from(max_decompressed).unwrap_or(u64::MAX);
            flate2::read::MultiGzDecoder::new(body)
                .take(limit.saturating_add(1))
                .read_to_end(&mut out)
                .map_err(|_| Refusal::Bad("body is not valid gzip".into()))?;
            if out.len() > max_decompressed {
                return Err(Refusal::TooLarge);
            }
            std::borrow::Cow::Owned(out)
        }
        Some(_) => return Err(Refusal::Unsupported("unsupported content encoding")),
    };
    Ok(raw)
}

fn span_count(req: &proto::ExportTraceServiceRequest) -> usize {
    req.resource_spans
        .iter()
        .flat_map(|r| &r.scope_spans)
        .map(|s| s.spans.len())
        .sum()
}

/// Protobuf success body of `signal`, with `partial_success` when items
/// were refused.
pub fn success_protobuf(signal: Signal, rejected: usize, message: &str) -> Vec<u8> {
    let rejected = i64::try_from(rejected).unwrap_or(i64::MAX);
    match signal {
        Signal::Traces => proto::ExportTraceServiceResponse {
            partial_success: (rejected > 0).then(|| proto::ExportTracePartialSuccess {
                rejected_spans: rejected,
                error_message: message.to_owned(),
            }),
        }
        .encode_to_vec(),
        Signal::Logs => proto::ExportLogsServiceResponse {
            partial_success: (rejected > 0).then(|| proto::ExportLogsPartialSuccess {
                rejected_log_records: rejected,
                error_message: message.to_owned(),
            }),
        }
        .encode_to_vec(),
        // An `ExportMetricsServiceResponse` without `partial_success`.
        Signal::Metrics => Vec::new(),
    }
}

/// Success body: `ExportTraceServiceResponse`, with `partial_success` when
/// spans were refused.
pub fn success_response(enc: Encoding, rejected: usize, message: &str) -> Response {
    signal_success_response(Signal::Traces, enc, rejected, message)
}

/// Success body of `signal` in the request's encoding.
pub fn signal_success_response(
    signal: Signal,
    enc: Encoding,
    rejected: usize,
    message: &str,
) -> Response {
    let body = match enc {
        Encoding::Protobuf => success_protobuf(signal, rejected, message),
        Encoding::Json => {
            let field = match signal {
                Signal::Traces => "rejectedSpans",
                Signal::Logs => "rejectedLogRecords",
                Signal::Metrics => "rejectedDataPoints",
            };
            let v = if rejected > 0 {
                json!({"partialSuccess": {field: rejected.to_string(), "errorMessage": message}})
            } else {
                json!({})
            };
            serde_json::to_vec(&v).unwrap_or_default()
        }
    };
    with_type(StatusCode::OK, enc, body)
}

fn with_type(status: StatusCode, enc: Encoding, body: Vec<u8>) -> Response {
    let mut r = (status, body).into_response();
    r.headers_mut().insert(
        http::header::CONTENT_TYPE,
        HeaderValue::from_static(enc.content_type()),
    );
    r
}

/// Error body: `google.rpc.Status` in the request's encoding.
pub fn refusal_response(enc: Encoding, refusal: &Refusal) -> Response {
    let (status, code, msg) = match refusal {
        Refusal::Bad(m) => (StatusCode::BAD_REQUEST, 3, m.as_str()),
        Refusal::TooLarge => (StatusCode::PAYLOAD_TOO_LARGE, 3, "request body too large"),
        Refusal::Unsupported(m) => (StatusCode::UNSUPPORTED_MEDIA_TYPE, 3, *m),
        Refusal::RateLimited => (StatusCode::TOO_MANY_REQUESTS, 8, "span rate limit exceeded"),
        Refusal::Unavailable => (StatusCode::SERVICE_UNAVAILABLE, 14, "recording unavailable"),
    };
    let body = match enc {
        Encoding::Protobuf => proto::RpcStatus {
            code,
            message: msg.to_owned(),
        }
        .encode_to_vec(),
        Encoding::Json => {
            serde_json::to_vec(&json!({"code": code, "message": msg})).unwrap_or_default()
        }
    };
    let mut r = with_type(status, enc, body);
    if matches!(refusal, Refusal::RateLimited | Refusal::Unavailable) {
        r.headers_mut()
            .insert(http::header::RETRY_AFTER, HeaderValue::from_static("5"));
    }
    r
}

/// Handler of `POST /v1/otlp/traces` (behind the gateway token).
pub async fn handle(
    State(st): State<Arc<AppState>>,
    axum::Extension(agent): axum::Extension<AgentIdentity>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    handle_signal(Signal::Traces, st, agent, headers, body).await
}

/// Handler of `POST /v1/otlp/metrics` (behind the gateway token): accepts
/// and drops.
pub async fn handle_metrics(
    State(st): State<Arc<AppState>>,
    axum::Extension(agent): axum::Extension<AgentIdentity>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    handle_signal(Signal::Metrics, st, agent, headers, body).await
}

/// Handler of `POST /v1/otlp/logs` (behind the gateway token).
pub async fn handle_logs(
    State(st): State<Arc<AppState>>,
    axum::Extension(agent): axum::Extension<AgentIdentity>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    handle_signal(Signal::Logs, st, agent, headers, body).await
}

async fn handle_signal(
    signal: Signal,
    st: Arc<AppState>,
    agent: AgentIdentity,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let rx = st.otlp.clone();
    if !rx.cfg.enabled {
        return crate::server::error_response(StatusCode::NOT_FOUND, "OTLP receiver disabled");
    }
    let Some(enc) = Encoding::from_headers(&headers) else {
        add(&rx.stats.refused, 1);
        return refusal_response(
            Encoding::Json,
            &Refusal::Unsupported(
                "content type must be application/x-protobuf or application/json",
            ),
        );
    };
    if body.len() > rx.cfg.max_body_bytes {
        add(&rx.stats.refused, 1);
        return refusal_response(enc, &Refusal::TooLarge);
    }
    let content_encoding = headers
        .get(http::header::CONTENT_ENCODING)
        .and_then(|v| v.to_str().ok())
        .map(str::to_owned);
    match export(&st, signal, agent, body, enc, content_encoding).await {
        Ok((rejected, message)) => signal_success_response(signal, enc, rejected, &message),
        Err(refusal) => refusal_response(enc, &refusal),
    }
}

/// Processes one export request of `signal` off the async runtime, under
/// the global concurrency limit. Shared by the HTTP routes and the gRPC
/// services.
pub async fn export(
    st: &Arc<AppState>,
    signal: Signal,
    agent: AgentIdentity,
    body: Bytes,
    enc: Encoding,
    content_encoding: Option<String>,
) -> Result<(usize, String), Refusal> {
    let rx = st.otlp.clone();
    if signal == Signal::Metrics {
        // Never decoded, never recorded, nothing to refuse.
        let bytes = body.len();
        drop(body);
        add(&rx.stats.metric_requests, 1);
        tracing::debug!(bytes, "OTLP metrics received and dropped");
        return Ok((0, String::new()));
    }
    let Ok(_permit) = st.concurrency.clone().try_acquire_owned() else {
        add(&rx.stats.refused, 1);
        return Err(Refusal::Unavailable);
    };
    let rec = st.rec.clone();
    let rx2 = rx.clone();
    let res = tokio::task::spawn_blocking(move || match signal {
        Signal::Traces => process(&rx2, &rec, &agent, &body, enc, content_encoding.as_deref()),
        Signal::Logs => process_logs(&rx2, &rec, &agent, &body, enc, content_encoding.as_deref()),
        Signal::Metrics => Ok((0, String::new())),
    })
    .await;
    match res {
        Ok(Ok(v)) => Ok(v),
        Ok(Err(refusal)) => {
            add(&rx.stats.refused, 1);
            Err(refusal)
        }
        Err(_) => {
            add(&rx.stats.errors, 1);
            Err(Refusal::Unavailable)
        }
    }
}

/// Decodes, maps and records one request. Returns the number of refused
/// spans and the message for `partial_success`.
pub fn process(
    rx: &Receiver,
    rec: &crate::recorder::Recorder,
    agent: &AgentIdentity,
    body: &[u8],
    enc: Encoding,
    content_encoding: Option<&str>,
) -> Result<(usize, String), Refusal> {
    let req = decode_body(body, enc, content_encoding, rx.cfg.max_decompressed_bytes)?;
    let n = span_count(&req);
    if n > rx.cfg.max_spans_per_request {
        return Err(Refusal::Bad(format!(
            "at most {} spans per request",
            rx.cfg.max_spans_per_request
        )));
    }
    if n > 0 && !rx.budget.take(&agent.id, n, Instant::now()) {
        return Err(Refusal::RateLimited);
    }
    add(&rx.stats.requests, 1);
    add(&rx.stats.spans, n);
    let mut mapped = mapping::map_request(
        &req,
        &mapping::agent_key(&agent.id),
        rx.cfg.content,
        &mut rx.memory(),
    );
    drop(req);
    add(&rx.stats.rejected_spans, mapped.rejected());
    add(&rx.stats.ignored_spans, mapped.ignored);
    add(&rx.stats.nested_spans, mapped.nested);
    add(&rx.stats.duplicate_spans, mapped.duplicates);

    let recorded = mapped.spans.len();
    let ak = mapping::agent_key(&agent.id);
    let now = Instant::now();
    for s in std::mem::take(&mut mapped.spans) {
        let (logs, hold) = {
            let mut l = rx.logs();
            let logs = l.buffer.take(&s.log_key, now);
            // Records of one span are emitted while it runs and leave in
            // the same log batch: a span that already has some is not held.
            let hold = !l.wait.is_zero()
                && logs.is_empty()
                && (s.content_in_logs || l.buffer.is_active(&ak, now))
                && logs::needs_logs(&s.events, &logs);
            (logs, hold)
        };
        if hold {
            rx.memory().mark_recorded(s.key);
            add(&rx.stats.held_spans, 1);
            let overflow = {
                let mut l = rx.logs();
                let due = now + l.wait;
                l.hold(logs::Held {
                    due,
                    agent: agent.clone(),
                    agent_key: ak,
                    span: s,
                    logs,
                })
            };
            if let Some(h) = overflow {
                record_held(rx, rec, h);
            }
            continue;
        }
        record_span(rx, rec, agent, s, logs)?;
    }
    // Counts only: span attributes are never logged.
    tracing::debug!(
        spans = mapped.received,
        recorded,
        rejected = mapped.rejected(),
        ignored = mapped.ignored,
        nested = mapped.nested,
        duplicates = mapped.duplicates,
        "OTLP traces received"
    );
    let mut msg = Vec::new();
    if mapped.rejected_invalid > 0 {
        msg.push(format!(
            "{} spans with invalid trace or span ids",
            mapped.rejected_invalid
        ));
    }
    if mapped.rejected_content > 0 {
        msg.push(format!(
            "{} spans carry content in clear (refused by otlp.content = reject)",
            mapped.rejected_content
        ));
    }
    Ok((mapped.rejected(), msg.join("; ")))
}

/// Records the events of one span, with its log records folded in.
fn record_span(
    rx: &Receiver,
    rec: &crate::recorder::Recorder,
    agent: &AgentIdentity,
    mut s: mapping::SpanEvents,
    logs: Vec<logs::LogDigest>,
) -> Result<(), Refusal> {
    let attached = logs::attach(&mut s.events, logs);
    let ag = undenia_format::Agent::new(agent.id.clone(), agent.name.clone());
    for e in &s.events {
        if let Err(e) = rec.record(e.kind.clone(), &ag, e.data.clone()) {
            add(&rx.stats.errors, 1);
            tracing::error!(error = %e, "cannot record OTLP span");
            return Err(Refusal::Unavailable);
        }
        add(&rx.stats.events, 1);
    }
    rx.memory().mark_recorded(s.key);
    add(&rx.stats.recorded_spans, 1);
    add(&rx.stats.log_records_attached, attached);
    Ok(())
}

/// Records a span that was held for its log records. Its exporter has had
/// its answer already: a failure is counted and logged.
fn record_held(rx: &Receiver, rec: &crate::recorder::Recorder, h: logs::Held) {
    let _ = record_span(rx, rec, &h.agent, h.span, h.logs);
}

/// Records the held spans that are due (all of them with `all`, at stop).
pub fn flush_held(rx: &Receiver, rec: &crate::recorder::Recorder, all: bool) -> usize {
    let due = rx.logs().due(Instant::now(), all);
    let n = due.len();
    for h in due {
        record_held(rx, rec, h);
    }
    n
}

/// Records held spans when they are due, until `stop`; then records the
/// rest. Runs next to the listeners.
pub async fn run_flusher(st: Arc<AppState>, stop: tokio_util::sync::CancellationToken) {
    let period = Duration::from_millis((st.otlp.cfg.logs_wait_ms / 4).clamp(20, 250));
    loop {
        tokio::select! {
            () = stop.cancelled() => break,
            () = tokio::time::sleep(period) => {}
        }
        let (rx, rec) = (st.otlp.clone(), st.rec.clone());
        let _ = tokio::task::spawn_blocking(move || flush_held(&rx, &rec, false)).await;
    }
    let (rx, rec) = (st.otlp.clone(), st.rec.clone());
    let _ = tokio::task::spawn_blocking(move || flush_held(&rx, &rec, true)).await;
}

/// Decodes one logs request and reduces its GenAI records to digests
/// waiting for their spans. Returns the number of refused records and the
/// message for `partial_success`.
pub fn process_logs(
    rx: &Receiver,
    rec: &crate::recorder::Recorder,
    agent: &AgentIdentity,
    body: &[u8],
    enc: Encoding,
    content_encoding: Option<&str>,
) -> Result<(usize, String), Refusal> {
    let req = decode_logs_body(body, enc, content_encoding, rx.cfg.max_decompressed_bytes)?;
    let n = logs::record_count(&req);
    if n > rx.cfg.max_spans_per_request {
        return Err(Refusal::Bad(format!(
            "at most {} log records per request",
            rx.cfg.max_spans_per_request
        )));
    }
    if n > 0 && !rx.budget.take(&agent.id, n, Instant::now()) {
        return Err(Refusal::RateLimited);
    }
    add(&rx.stats.log_requests, 1);
    add(&rx.stats.log_records, n);
    let mapped = {
        let mut l = rx.logs();
        logs::map_logs(
            &req,
            &mapping::agent_key(&agent.id),
            rx.cfg.content,
            &mut l.buffer,
            Instant::now(),
        )
    };
    drop(req);
    add(&rx.stats.log_records_buffered, mapped.buffered);
    add(&rx.stats.log_records_ignored, mapped.ignored);
    add(&rx.stats.log_records_rejected, mapped.rejected);
    flush_held(rx, rec, false);
    // Counts only: log bodies and attributes are never logged.
    tracing::debug!(
        records = mapped.received,
        buffered = mapped.buffered,
        ignored = mapped.ignored,
        rejected = mapped.rejected,
        "OTLP logs received"
    );
    let msg = if mapped.rejected > 0 {
        format!(
            "{} log records carry content in clear (refused by otlp.content = reject)",
            mapped.rejected
        )
    } else {
        String::new()
    };
    Ok((mapped.rejected, msg))
}

#[cfg(test)]
mod tests;
