// SPDX-License-Identifier: Apache-2.0

//! OTLP/HTTP trace receiver (`POST /v1/otlp/traces`): turns OpenTelemetry
//! GenAI spans into declared Undenia evidence.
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
//! [`mapping::content_hash`] for the exact hashed form. Design:
//! `design/0002-otel-receiver.md`.

pub mod json;
pub mod mapping;
pub mod proto;
pub mod tables;
pub mod value;

use std::collections::HashMap;
use std::io::Read;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;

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

/// Route of the receiver on the agent listener.
pub const PATH: &str = "/v1/otlp/traces";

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
    /// Counters.
    pub stats: Stats,
}

impl Receiver {
    /// A receiver for `cfg`.
    pub fn new(cfg: OtlpConfig) -> Self {
        Self {
            budget: Budget::new(cfg.spans_per_minute),
            memory: Mutex::new(mapping::Memory::new(cfg.remembered_spans)),
            stats: Stats::default(),
            cfg,
        }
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

/// Decompresses (`gzip` or none) and decodes a request body.
pub fn decode_body(
    body: &[u8],
    encoding: Encoding,
    content_encoding: Option<&str>,
    max_decompressed: usize,
) -> Result<proto::ExportTraceServiceRequest, Refusal> {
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
    match encoding {
        Encoding::Protobuf => proto::ExportTraceServiceRequest::decode(raw.as_ref())
            .map_err(|_| Refusal::Bad("body is not a valid OTLP protobuf message".into())),
        Encoding::Json => json::decode(&raw).map_err(Refusal::Bad),
    }
}

fn span_count(req: &proto::ExportTraceServiceRequest) -> usize {
    req.resource_spans
        .iter()
        .flat_map(|r| &r.scope_spans)
        .map(|s| s.spans.len())
        .sum()
}

/// Success body: `ExportTraceServiceResponse`, with `partial_success` when
/// spans were refused.
pub fn success_response(enc: Encoding, rejected: usize, message: &str) -> Response {
    let rejected = i64::try_from(rejected).unwrap_or(i64::MAX);
    let body = match enc {
        Encoding::Protobuf => proto::ExportTraceServiceResponse {
            partial_success: (rejected > 0).then(|| proto::ExportTracePartialSuccess {
                rejected_spans: rejected,
                error_message: message.to_owned(),
            }),
        }
        .encode_to_vec(),
        Encoding::Json => {
            let v = if rejected > 0 {
                json!({"partialSuccess": {"rejectedSpans": rejected.to_string(), "errorMessage": message}})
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
    let Ok(_permit) = st.concurrency.clone().try_acquire_owned() else {
        add(&rx.stats.refused, 1);
        return refusal_response(enc, &Refusal::Unavailable);
    };
    let content_encoding = headers
        .get(http::header::CONTENT_ENCODING)
        .and_then(|v| v.to_str().ok())
        .map(str::to_owned);
    let rec = st.rec.clone();
    let rx2 = rx.clone();
    let res = tokio::task::spawn_blocking(move || {
        process(&rx2, &rec, &agent, &body, enc, content_encoding.as_deref())
    })
    .await;
    match res {
        Ok(Ok((rejected, message))) => success_response(enc, rejected, &message),
        Ok(Err(refusal)) => {
            add(&rx.stats.refused, 1);
            refusal_response(enc, &refusal)
        }
        Err(_) => {
            add(&rx.stats.errors, 1);
            refusal_response(enc, &Refusal::Unavailable)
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
    let mapped = mapping::map_request(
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

    let ag = undenia_format::Agent::new(agent.id.clone(), agent.name.clone());
    for s in mapped.spans.iter() {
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
    }
    // Counts only: span attributes are never logged.
    tracing::debug!(
        spans = mapped.received,
        recorded = mapped.spans.len(),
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

#[cfg(test)]
mod tests;
