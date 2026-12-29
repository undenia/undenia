// SPDX-License-Identifier: Apache-2.0

//! LLM proxy: forwards OpenAI-, Anthropic- and generic HTTP API calls to the
//! configured upstream with the real provider key, records `llm.request` and
//! `llm.response`, and streams responses to the agent without buffering them
//! whole.

use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::{Duration, Instant};

use axum::body::Body;
use axum::extract::{Request, State};
use axum::response::{IntoResponse, Response};
use bytes::Bytes;
use futures_util::Stream;
use http::{HeaderMap, HeaderName, HeaderValue, StatusCode};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::future::Future;
use tokio::sync::OwnedSemaphorePermit;
use undenia_format::bytes::b64_encode;
use undenia_format::{Agent, Kind};

use crate::config::{ProviderKind, UpstreamConfig};
use crate::recorder::{BodyRef, Recorder};
use crate::secret::Secret;
use crate::server::{error_response, AppState};
use crate::token::AgentIdentity;
use crate::usage::{gemini_path_info, request_info, response_usage, SseUsage};
use crate::util::{new_uuid7, sanitize};

/// Longest endpoint path recorded.
const MAX_ENDPOINT_BYTES: usize = 256;

/// A configured upstream with its key loaded.
pub struct UpstreamRt {
    /// Configuration.
    pub cfg: UpstreamConfig,
    /// Real provider key.
    pub key: Option<Secret>,
    /// Provider name recorded in events.
    pub provider: String,
}

impl std::fmt::Debug for UpstreamRt {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("UpstreamRt")
            .field("name", &self.cfg.name)
            .field("provider", &self.provider)
            .finish()
    }
}

/// Request headers never forwarded upstream.
const DROP_REQUEST: &[&str] = &[
    "host",
    "connection",
    "keep-alive",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "authorization",
    "x-api-key",
    "api-key",
    "x-goog-api-key",
    "cookie",
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "accept-encoding",
];

/// Response headers never returned to the agent.
const DROP_RESPONSE: &[&str] = &[
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "set-cookie",
    "authorization",
    "x-api-key",
    "api-key",
    "x-goog-api-key",
];

/// Header returned to the agent with the gateway's request id.
pub const REQUEST_ID_HEADER: &str = "x-undenia-request-id";

/// Copies request headers, dropping credentials and hop-by-hop headers.
pub fn forward_request_headers(src: &HeaderMap) -> HeaderMap {
    let mut out = HeaderMap::new();
    for (k, v) in src {
        if !DROP_REQUEST.contains(&k.as_str()) {
            out.append(k.clone(), v.clone());
        }
    }
    out.insert(
        http::header::ACCEPT_ENCODING,
        HeaderValue::from_static("identity"),
    );
    out
}

/// Copies response headers, dropping credentials, cookies, hop-by-hop headers
/// and any header whose value contains a provider key.
pub fn forward_response_headers(src: &HeaderMap, key: Option<&Secret>) -> HeaderMap {
    let mut out = HeaderMap::new();
    for (k, v) in src {
        if DROP_RESPONSE.contains(&k.as_str()) {
            continue;
        }
        if let Some(key) = key {
            let kb = key.expose().as_bytes();
            if !kb.is_empty() && v.as_bytes().windows(kb.len()).any(|w| w == kb) {
                continue;
            }
        }
        out.append(k.clone(), v.clone());
    }
    out
}

fn auth_header(up: &UpstreamRt) -> Option<(HeaderName, HeaderValue)> {
    let key = up.key.as_ref()?;
    let (name, value) = match up.cfg.kind {
        ProviderKind::Openai => (
            http::header::AUTHORIZATION,
            format!("Bearer {}", key.expose()),
        ),
        ProviderKind::Anthropic => (
            HeaderName::from_static("x-api-key"),
            key.expose().to_owned(),
        ),
        ProviderKind::Generic => {
            let name = HeaderName::from_bytes(up.cfg.auth_header.as_deref()?.as_bytes()).ok()?;
            let value = match &up.cfg.auth_scheme {
                Some(s) => format!("{s} {}", key.expose()),
                None => key.expose().to_owned(),
            };
            (name, value)
        }
    };
    let mut value = HeaderValue::from_str(&value).ok()?;
    value.set_sensitive(true);
    Some((name, value))
}

/// Splits `/<upstream>/<rest>`; refuses traversal and odd characters.
pub fn split_path(path: &str) -> Option<(&str, &str)> {
    let p = path.strip_prefix('/')?;
    let (name, rest) = match p.split_once('/') {
        Some((n, r)) => (n, r),
        None => (p, ""),
    };
    if !crate::config::is_valid_name(name) {
        return None;
    }
    if rest.starts_with('/')
        || rest.split('/').any(|s| s == ".." || s == ".")
        || rest.contains("//")
        || rest.contains(['\\', '#', '?'])
        || has_encoded_separator(rest)
    {
        return None;
    }
    Some((name, rest))
}

/// True when `s` holds a percent-encoded dot, slash or backslash (`%2e`,
/// `%2f`, `%5c`, any case). URL parsers decode `%2e%2e` into `..` and would
/// leave the base path; no provider API needs these in a path.
fn has_encoded_separator(s: &str) -> bool {
    let b = s.as_bytes();
    b.windows(3).any(|w| {
        w[0] == b'%'
            && matches!(
                (w[1].to_ascii_lowercase(), w[2].to_ascii_lowercase()),
                (b'2', b'e') | (b'2', b'f') | (b'5', b'c')
            )
    })
}

/// Builds the upstream URL; the authority always comes from the base URL.
pub fn upstream_url(base: &str, rest: &str, query: Option<&str>) -> Option<reqwest::Url> {
    let base_url = reqwest::Url::parse(base).ok()?;
    let mut s = base.trim_end_matches('/').to_owned();
    if !rest.is_empty() {
        s.push('/');
        s.push_str(rest);
    }
    if let Some(q) = query {
        s.push('?');
        s.push_str(q);
    }
    let url = reqwest::Url::parse(&s).ok()?;
    // The parsed (normalized) path must stay under the base path.
    let base_path = base_url.path().trim_end_matches('/');
    let under_base = url.path() == base_path
        || url.path() == "/" && base_path.is_empty()
        || url
            .path()
            .strip_prefix(base_path)
            .is_some_and(|r| r.starts_with('/'));
    (url.scheme() == base_url.scheme()
        && url.host_str() == base_url.host_str()
        && url.port_or_known_default() == base_url.port_or_known_default()
        && url.username().is_empty()
        && url.password().is_none()
        && url.fragment().is_none()
        && under_base)
        .then_some(url)
}

fn agent_of(id: &AgentIdentity) -> Agent {
    Agent::new(id.id.clone(), id.name.clone())
}

struct ReqMeta {
    agent: Agent,
    provider: String,
    upstream: String,
    request_id: String,
    model: String,
    stream: bool,
    endpoint: String,
    started: Instant,
}

impl ReqMeta {
    fn base_data(&self) -> Map<String, Value> {
        let mut d = Map::new();
        d.insert("provider".into(), json!(self.provider));
        d.insert("model".into(), json!(self.model));
        d.insert("request_id".into(), json!(self.request_id));
        d.insert("upstream".into(), json!(self.upstream));
        d.insert("endpoint".into(), json!(self.endpoint));
        d.insert("stream".into(), json!(self.stream));
        d
    }
}

/// The LLM proxy handler, mounted as the router fallback.
pub async fn handle(State(st): State<Arc<AppState>>, req: Request) -> Response {
    let Some(agent) = req.extensions().get::<AgentIdentity>().cloned() else {
        return error_response(StatusCode::UNAUTHORIZED, "authentication required");
    };
    let path = req.uri().path().to_owned();
    let Some((name, rest)) = split_path(&path) else {
        return error_response(StatusCode::NOT_FOUND, "unknown route");
    };
    let Some(up) = st.upstreams.get(name).cloned() else {
        return error_response(StatusCode::NOT_FOUND, "unknown upstream");
    };
    let Some(url) = upstream_url(&up.cfg.base_url, rest, req.uri().query()) else {
        return error_response(StatusCode::BAD_REQUEST, "invalid path");
    };
    let Ok(permit) = st.concurrency.clone().try_acquire_owned() else {
        return error_response(StatusCode::SERVICE_UNAVAILABLE, "gateway busy");
    };

    let max = st.limits.max_request_bytes;
    if let Some(len) = req
        .headers()
        .get(http::header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<u64>().ok())
    {
        if len > max as u64 {
            return error_response(StatusCode::PAYLOAD_TOO_LARGE, "request body too large");
        }
    }
    let (parts, body) = req.into_parts();
    let body = match axum::body::to_bytes(body, max).await {
        Ok(b) => b,
        Err(_) => return error_response(StatusCode::PAYLOAD_TOO_LARGE, "request body too large"),
    };

    let mut info = request_info(&body);
    // Gemini dialect: the Gemini API names the model in the path
    // (`/models/<model>:streamGenerateContent`), not in the body.
    if up.cfg.kind == ProviderKind::Generic && info.model.is_empty() {
        if let Some(g) = gemini_path_info(rest) {
            info = g;
        }
    }
    let meta = ReqMeta {
        agent: agent_of(&agent),
        provider: up.provider.clone(),
        upstream: up.cfg.name.clone(),
        request_id: new_uuid7().to_string(),
        model: info.model,
        stream: info.stream,
        endpoint: sanitize(&format!("/{rest}"), MAX_ENDPOINT_BYTES),
        started: Instant::now(),
    };

    // Record the request before forwarding it: no evidence, no call.
    let rec = st.rec.clone();
    let recorded = {
        let rec = rec.clone();
        let body = body.clone();
        let mut data = meta.base_data();
        let method = parts.method.as_str().to_owned();
        let agent = meta.agent.clone();
        tokio::task::spawn_blocking(move || -> Result<BodyRef, crate::error::RecordError> {
            let b = rec.store_body(&body)?;
            b.insert_into(&mut data, "body");
            data.insert("tokens_in".into(), json!(0));
            data.insert("tokens_out".into(), json!(0));
            data.insert("method".into(), json!(method));
            rec.record(Kind::LlmRequest, &agent, data)?;
            Ok(b)
        })
        .await
    };
    match recorded {
        Ok(Ok(_)) => {}
        Ok(Err(e)) => {
            tracing::error!(error = %e, "cannot record LLM request; refusing it");
            return error_response(StatusCode::SERVICE_UNAVAILABLE, "recording unavailable");
        }
        Err(_) => return error_response(StatusCode::SERVICE_UNAVAILABLE, "recording unavailable"),
    }

    let mut headers = forward_request_headers(&parts.headers);
    if let Some((k, v)) = auth_header(&up) {
        headers.insert(k, v);
    }
    let send = st
        .http
        .request(parts.method.clone(), url)
        .headers(headers)
        .body(body)
        .send();
    let resp = match tokio::time::timeout(
        Duration::from_secs(st.limits.response_timeout_secs),
        send,
    )
    .await
    {
        Ok(Ok(r)) => r,
        Ok(Err(e)) => {
            tracing::warn!(upstream = %up.cfg.name, error = %e.without_url(), "upstream request failed");
            finalize_error(&rec, &meta, "upstream_error");
            return error_response(StatusCode::BAD_GATEWAY, "upstream unavailable");
        }
        Err(_) => {
            finalize_error(&rec, &meta, "upstream_timeout");
            return error_response(StatusCode::GATEWAY_TIMEOUT, "upstream timeout");
        }
    };

    let status = resp.status();
    let mut out_headers = forward_response_headers(resp.headers(), up.key.as_ref());
    if let Ok(v) = HeaderValue::from_str(&meta.request_id) {
        out_headers.insert(HeaderName::from_static(REQUEST_ID_HEADER), v);
    }
    let is_sse = resp
        .headers()
        .get(http::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| v.starts_with("text/event-stream"));

    let idle = Duration::from_secs(st.limits.stream_idle_timeout_secs);
    let tap = Tap {
        inner: Box::pin(resp.bytes_stream()),
        idle_dur: idle,
        idle: Box::pin(tokio::time::sleep(idle)),
        cap: Capture::new(st.limits.max_capture_bytes, is_sse),
        fin: Some(Finalizer {
            pending: rec.begin_pending(),
            rec,
            meta,
            status: status.as_u16(),
        }),
        _permit: permit,
    };
    let mut response = Response::new(Body::from_stream(tap));
    *response.status_mut() = status;
    *response.headers_mut() = out_headers;
    response
}

fn finalize_error(rec: &Arc<Recorder>, meta: &ReqMeta, outcome: &str) {
    let mut d = meta.base_data();
    d.insert(
        "body_sha256".into(),
        json!(b64_encode(&Sha256::digest(b""))),
    );
    d.insert("body_bytes".into(), json!(0));
    d.insert("body_stored".into(), json!(false));
    d.insert("tokens_in".into(), json!(0));
    d.insert("tokens_out".into(), json!(0));
    d.insert("status".into(), json!(0));
    d.insert("outcome".into(), json!(outcome));
    d.insert("latency_ms".into(), json!(elapsed_ms(meta.started)));
    if let Err(e) = rec.record(Kind::LlmResponse, &meta.agent, d) {
        tracing::error!(error = %e, "cannot record LLM response");
    }
}

fn elapsed_ms(t: Instant) -> u64 {
    u64::try_from(t.elapsed().as_millis())
        .unwrap_or(u64::MAX)
        .min(undenia_format::MAX_SAFE_INTEGER)
}

/// Bounded capture of a response body.
struct Capture {
    hasher: Sha256,
    buf: Vec<u8>,
    max: usize,
    overflow: bool,
    total: u64,
    sse: Option<SseUsage>,
}

impl Capture {
    fn new(max: usize, is_sse: bool) -> Self {
        Self {
            hasher: Sha256::new(),
            buf: Vec::new(),
            max,
            overflow: false,
            total: 0,
            sse: is_sse.then(SseUsage::default),
        }
    }

    fn feed(&mut self, b: &[u8]) {
        self.hasher.update(b);
        self.total += b.len() as u64;
        if let Some(s) = &mut self.sse {
            s.feed(b);
        }
        if !self.overflow {
            if self.buf.len() + b.len() > self.max {
                self.overflow = true;
                self.buf = Vec::new();
            } else {
                self.buf.extend_from_slice(b);
            }
        }
    }
}

struct Finalizer {
    rec: Arc<Recorder>,
    meta: ReqMeta,
    status: u16,
    /// Holds shutdown until the response event is recorded.
    pending: crate::recorder::PendingRecord,
}

impl Finalizer {
    fn run(self, mut cap: Capture, outcome: &'static str) {
        let mut job = move || {
            // Moved into the job so shutdown waits until the record is written.
            let _pending = &self.pending;
            let usage = match &mut cap.sse {
                Some(s) => {
                    s.finish();
                    s.usage.clone()
                }
                None if !cap.overflow => response_usage(&cap.buf),
                None => Default::default(),
            };
            let mut d = self.meta.base_data();
            if !usage.model.is_empty() {
                d.insert("model".into(), json!(usage.model));
            }
            if cap.overflow {
                let raw = std::mem::take(&mut cap.hasher).finalize();
                d.insert("body_sha256".into(), json!(b64_encode(&raw)));
                d.insert("body_bytes".into(), json!(cap.total));
                d.insert("body_stored".into(), json!(false));
                d.insert("body_truncated".into(), json!(true));
            } else {
                match self.rec.store_body(&cap.buf) {
                    Ok(b) => b.insert_into(&mut d, "body"),
                    Err(e) => {
                        tracing::error!(error = %e, "cannot store LLM response body");
                        let raw = std::mem::take(&mut cap.hasher).finalize();
                        d.insert("body_sha256".into(), json!(b64_encode(&raw)));
                        d.insert("body_bytes".into(), json!(cap.total));
                        d.insert("body_stored".into(), json!(false));
                    }
                }
            }
            d.insert("tokens_in".into(), json!(usage.tokens_in));
            d.insert("tokens_out".into(), json!(usage.tokens_out));
            d.insert("status".into(), json!(self.status));
            d.insert("outcome".into(), json!(outcome));
            d.insert("latency_ms".into(), json!(elapsed_ms(self.meta.started)));
            if !usage.response_id.is_empty() {
                d.insert("upstream_response_id".into(), json!(usage.response_id));
            }
            if let Err(e) = self.rec.record(Kind::LlmResponse, &self.meta.agent, d) {
                tracing::error!(error = %e, "cannot record LLM response");
            }
        };
        match tokio::runtime::Handle::try_current() {
            Ok(h) => {
                h.spawn_blocking(job);
            }
            Err(_) => job(),
        }
    }
}

type ByteStream = Pin<Box<dyn Stream<Item = reqwest::Result<Bytes>> + Send>>;

/// Forwards the upstream body chunk by chunk while hashing and capturing it.
struct Tap {
    inner: ByteStream,
    idle_dur: Duration,
    idle: Pin<Box<tokio::time::Sleep>>,
    cap: Capture,
    fin: Option<Finalizer>,
    _permit: OwnedSemaphorePermit,
}

impl Tap {
    fn finish(&mut self, outcome: &'static str) {
        if let Some(f) = self.fin.take() {
            let cap = std::mem::replace(&mut self.cap, Capture::new(0, false));
            f.run(cap, outcome);
        }
    }
}

impl Stream for Tap {
    type Item = Result<Bytes, std::io::Error>;

    fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        if self.fin.is_none() {
            return Poll::Ready(None);
        }
        match self.inner.as_mut().poll_next(cx) {
            Poll::Ready(Some(Ok(b))) => {
                self.cap.feed(&b);
                let deadline = tokio::time::Instant::now() + self.idle_dur;
                self.idle.as_mut().reset(deadline);
                Poll::Ready(Some(Ok(b)))
            }
            Poll::Ready(Some(Err(e))) => {
                tracing::warn!(error = %e.without_url(), "upstream stream failed");
                self.finish("upstream_error");
                Poll::Ready(Some(Err(std::io::Error::other("upstream stream failed"))))
            }
            Poll::Ready(None) => {
                self.finish("complete");
                Poll::Ready(None)
            }
            Poll::Pending => {
                if self.idle.as_mut().poll(cx).is_ready() {
                    self.finish("idle_timeout");
                    Poll::Ready(Some(Err(std::io::Error::new(
                        std::io::ErrorKind::TimedOut,
                        "upstream stream idle",
                    ))))
                } else {
                    Poll::Pending
                }
            }
        }
    }
}

impl Drop for Tap {
    fn drop(&mut self) {
        // The agent disconnected before the end of the body.
        self.finish("aborted");
    }
}

impl IntoResponse for crate::token::TokenError {
    fn into_response(self) -> Response {
        error_response(StatusCode::UNAUTHORIZED, &self.to_string())
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn encoded_traversal_never_leaves_the_base_path() {
        let base = "https://myres.openai.azure.com/openai/deployments/gpt-4o-allowed";
        for p in [
            "/azure/%2e%2e/%2E%2E/%2e%2e/admin/keys",
            "/azure/.%2e/other-deployment/chat/completions",
            "/azure/%2E./x",
            "/azure/a%2fb",
            "/azure/a%2Fb",
            "/azure/a%5cb",
            "/azure/x#frag/../../y",
            "/azure/x?y",
        ] {
            assert!(super::split_path(p).is_none(), "{p} must be refused");
        }
        let (_, rest) = super::split_path("/azure/chat/completions").unwrap();
        let u = super::upstream_url(base, rest, Some("api-version=1")).unwrap();
        assert_eq!(
            u.as_str(),
            "https://myres.openai.azure.com/openai/deployments/gpt-4o-allowed/chat/completions?api-version=1"
        );
        // Even if a traversal reached upstream_url, the base path is kept.
        assert!(super::upstream_url(base, "%2e%2e/%2e%2e/admin", None).is_none());
        assert!(super::upstream_url(base, "..%2f..%2fadmin", None)
            .is_some_and(|u| u.path().starts_with("/openai/deployments/gpt-4o-allowed/")));
        assert!(super::upstream_url("https://api.openai.com", "v1/models", None).is_some());
        assert!(super::upstream_url("https://api.openai.com/", "v1/models", None).is_some());
    }

    use super::*;
    use proptest::prelude::*;

    #[test]
    fn paths() {
        assert_eq!(
            split_path("/openai/v1/chat/completions"),
            Some(("openai", "v1/chat/completions"))
        );
        assert_eq!(split_path("/anthropic"), Some(("anthropic", "")));
        assert_eq!(split_path("/openai/v1/../admin"), None);
        assert_eq!(split_path("/openai//evil.com/x"), None);
        assert_eq!(split_path("/Open/x"), None);
        assert_eq!(split_path("openai/x"), None);
    }

    #[test]
    fn urls_keep_authority() {
        let u = upstream_url("https://api.openai.com", "v1/chat/completions", None).unwrap();
        assert_eq!(u.as_str(), "https://api.openai.com/v1/chat/completions");
        let u = upstream_url("https://host/base/", "v1/x", Some("a=1")).unwrap();
        assert_eq!(u.as_str(), "https://host/base/v1/x?a=1");
        assert!(upstream_url("https://host", "@evil.com/x", None)
            .is_some_and(|u| u.host_str() == Some("host")));
    }

    #[test]
    fn credentials_never_forwarded() {
        let mut h = HeaderMap::new();
        h.insert("authorization", "Bearer ugw1.x.y".parse().unwrap());
        h.insert("x-api-key", "ugw1.x.y".parse().unwrap());
        h.insert("cookie", "a=b".parse().unwrap());
        h.insert("anthropic-version", "2023-06-01".parse().unwrap());
        let out = forward_request_headers(&h);
        assert!(out.get("authorization").is_none());
        assert!(out.get("x-api-key").is_none());
        assert!(out.get("cookie").is_none());
        assert_eq!(out.get("anthropic-version").unwrap(), "2023-06-01");
        assert_eq!(out.get("accept-encoding").unwrap(), "identity");
    }

    #[test]
    fn provider_key_never_returned() {
        let key = Secret::new("sk-test-provider-key-0123456789");
        let mut h = HeaderMap::new();
        h.insert("x-echo", "sk-test-provider-key-0123456789".parse().unwrap());
        h.insert("x-api-key", "anything".parse().unwrap());
        h.insert("set-cookie", "s=1".parse().unwrap());
        h.insert("content-type", "application/json".parse().unwrap());
        let out = forward_response_headers(&h, Some(&key));
        assert_eq!(out.len(), 1);
        assert!(out.get("content-type").is_some());
    }

    proptest! {
        #[test]
        fn split_path_never_allows_traversal(p in "/[a-z]{1,8}(/[a-z.]{0,5}){0,5}") {
            if let Some((_, rest)) = split_path(&p) {
                prop_assert!(!rest.split('/').any(|s| s == ".."));
            }
        }

        #[test]
        fn upstream_host_is_fixed(rest in "[ -~]{0,64}") {
            if let Some(u) = upstream_url("https://api.example.com", &rest, None) {
                prop_assert_eq!(u.host_str(), Some("api.example.com"));
            }
        }
    }
}
