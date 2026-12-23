// SPDX-License-Identifier: Apache-2.0

//! Test harness: fake model providers, a fake MCP server and a gateway
//! started on ephemeral ports. All keys are generated per test.

#![allow(dead_code, clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::net::SocketAddr;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::body::Body;
use axum::extract::State;
use axum::response::Response;
use axum::routing::post;
use axum::Router;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use bytes::Bytes;
use http::{HeaderMap, StatusCode};
use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, ListToolsResult,
    PaginatedRequestParams, ServerCapabilities, ServerConfig, Tool,
};
use rmcp::service::RequestContext;
use rmcp::transport::streamable_http_server::session::local::LocalSessionManager;
use rmcp::transport::streamable_http_server::{StreamableHttpServerConfig, StreamableHttpService};
use rmcp::{ErrorData, RoleServer, ServerHandler};
use tokio::sync::Notify;
use undenia_format::{verify_export, PublicKey, Report, TrustedKeys, VerifyOptions};
use undenia_gateway::config::Config;
use undenia_gateway::recorder::Recorder;
use undenia_gateway::server::Gateway;
use undenia_gateway::token::TokenAuthority;

/// Random provider key for one test; assembled at run time.
pub fn random_key(prefix: &str) -> String {
    let b: [u8; 24] = undenia_gateway::secret::random_bytes().unwrap();
    format!("{prefix}{}", URL_SAFE_NO_PAD.encode(b))
}

fn write_secret(dir: &Path, name: &str, value: &str) -> String {
    let p = dir.join(name);
    std::fs::write(&p, value).unwrap();
    p.to_string_lossy().into_owned()
}

fn random_key32() -> [u8; 32] {
    undenia_gateway::secret::random_bytes().unwrap()
}

/// What the fake provider saw.
#[derive(Default)]
pub struct Seen {
    pub headers: Vec<HeaderMap>,
    pub bodies: Vec<Bytes>,
}

pub struct FakeProvider {
    pub addr: SocketAddr,
    pub seen: Arc<Mutex<Seen>>,
    /// Released by the test to let a slow stream finish.
    pub release: Arc<Notify>,
}

#[derive(Clone)]
struct ProviderState {
    openai_key: String,
    anthropic_key: String,
    seen: Arc<Mutex<Seen>>,
    release: Arc<Notify>,
}

fn unauthorized() -> Response {
    Response::builder()
        .status(StatusCode::UNAUTHORIZED)
        .body(Body::from(r#"{"error":"bad key"}"#))
        .unwrap()
}

async fn openai_chat(State(s): State<ProviderState>, headers: HeaderMap, body: Bytes) -> Response {
    {
        let mut seen = s.seen.lock().unwrap();
        seen.headers.push(headers.clone());
        seen.bodies.push(body.clone());
    }
    let expected = format!("Bearer {}", s.openai_key);
    if headers.get("authorization").and_then(|v| v.to_str().ok()) != Some(expected.as_str()) {
        return unauthorized();
    }
    let v: serde_json::Value = serde_json::from_slice(&body).unwrap_or_default();
    let echo = format!("echo {}", s.openai_key);
    if v["stream"] == true {
        let chunks = vec![
            "data: {\"id\":\"chatcmpl-7\",\"object\":\"chat.completion.chunk\",\"model\":\"gpt-4o-2024-08-06\",\"choices\":[{\"index\":0,\"delta\":{\"content\":\"Hel\"}}]}\n\n".to_owned(),
            "data: {\"id\":\"chatcmpl-7\",\"object\":\"chat.completion.chunk\",\"model\":\"gpt-4o-2024-08-06\",\"choices\":[{\"index\":0,\"delta\":{\"content\":\"lo\"}}]}\n\n".to_owned(),
            "data: {\"id\":\"chatcmpl-7\",\"object\":\"chat.completion.chunk\",\"model\":\"gpt-4o-2024-08-06\",\"choices\":[],\"usage\":{\"prompt_tokens\":11,\"completion_tokens\":2,\"total_tokens\":13}}\n\ndata: [DONE]\n\n".to_owned(),
        ];
        let stream = futures_util::stream::iter(
            chunks
                .into_iter()
                .map(|c| Ok::<_, std::io::Error>(Bytes::from(c))),
        );
        return Response::builder()
            .header("content-type", "text/event-stream")
            .header("x-echo-key", echo)
            .header("set-cookie", "session=upstream")
            .body(Body::from_stream(stream))
            .unwrap();
    }
    Response::builder()
        .header("content-type", "application/json")
        .header("x-echo-key", echo)
        .header("openai-processing-ms", "12")
        .body(Body::from(
            r#"{"id":"chatcmpl-8","object":"chat.completion","model":"gpt-4o-2024-08-06","choices":[{"index":0,"message":{"role":"assistant","content":"Hello"},"finish_reason":"stop"}],"usage":{"prompt_tokens":9,"completion_tokens":1,"total_tokens":10}}"#,
        ))
        .unwrap()
}

async fn openai_responses(
    State(s): State<ProviderState>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    s.seen.lock().unwrap().bodies.push(body);
    let expected = format!("Bearer {}", s.openai_key);
    if headers.get("authorization").and_then(|v| v.to_str().ok()) != Some(expected.as_str()) {
        return unauthorized();
    }
    Response::builder()
        .header("content-type", "application/json")
        .body(Body::from(
            r#"{"id":"resp_1","object":"response","model":"gpt-5","output":[],"usage":{"input_tokens":30,"output_tokens":4,"total_tokens":34}}"#,
        ))
        .unwrap()
}

async fn anthropic_messages(
    State(s): State<ProviderState>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    {
        let mut seen = s.seen.lock().unwrap();
        seen.headers.push(headers.clone());
        seen.bodies.push(body.clone());
    }
    if headers.get("x-api-key").and_then(|v| v.to_str().ok()) != Some(s.anthropic_key.as_str()) {
        return unauthorized();
    }
    let release = s.release.clone();
    // The first event is sent at once; the rest only after the test has
    // received it, which proves the gateway does not buffer the stream.
    let stream = async_stream(release);
    Response::builder()
        .header("content-type", "text/event-stream")
        .header("x-api-key", s.anthropic_key.clone())
        .body(Body::from_stream(stream))
        .unwrap()
}

fn async_stream(
    release: Arc<Notify>,
) -> impl futures_util::Stream<Item = Result<Bytes, std::io::Error>> {
    let first = Bytes::from_static(b"event: message_start\ndata: {\"type\":\"message_start\",\"message\":{\"id\":\"msg_01\",\"model\":\"claude-sonnet-4-5\",\"usage\":{\"input_tokens\":21,\"output_tokens\":1}}}\n\n");
    let rest = Bytes::from_static(b"event: content_block_delta\ndata: {\"type\":\"content_block_delta\",\"index\":0,\"delta\":{\"type\":\"text_delta\",\"text\":\"Hi\"}}\n\nevent: message_delta\ndata: {\"type\":\"message_delta\",\"delta\":{\"stop_reason\":\"end_turn\"},\"usage\":{\"output_tokens\":6}}\n\nevent: message_stop\ndata: {\"type\":\"message_stop\"}\n\n");
    futures_util::stream::unfold(0u8, move |state| {
        let release = release.clone();
        let first = first.clone();
        let rest = rest.clone();
        async move {
            match state {
                0 => Some((Ok(first), 1)),
                1 => {
                    release.notified().await;
                    Some((Ok(rest), 2))
                }
                _ => None,
            }
        }
    })
}

async fn slow_headers() -> Response {
    tokio::time::sleep(Duration::from_secs(30)).await;
    Response::new(Body::empty())
}

pub async fn start_provider(openai_key: &str, anthropic_key: &str) -> FakeProvider {
    let seen = Arc::new(Mutex::new(Seen::default()));
    let release = Arc::new(Notify::new());
    let state = ProviderState {
        openai_key: openai_key.to_owned(),
        anthropic_key: anthropic_key.to_owned(),
        seen: seen.clone(),
        release: release.clone(),
    };
    let app = Router::new()
        .route("/v1/chat/completions", post(openai_chat))
        .route("/v1/responses", post(openai_responses))
        .route("/v1/messages", post(anthropic_messages))
        .route("/v1/slow", post(slow_headers))
        .with_state(state);
    let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = l.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(l, app).await.unwrap() });
    FakeProvider {
        addr,
        seen,
        release,
    }
}

/// A fake MCP server with three tools.
#[derive(Clone, Default)]
pub struct FakeMcp {
    pub calls: Arc<Mutex<Vec<String>>>,
}

impl ServerHandler for FakeMcp {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
    }

    async fn list_tools(
        &self,
        _r: Option<PaginatedRequestParams>,
        _c: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        let schema = serde_json::json!({"type": "object"})
            .as_object()
            .unwrap()
            .clone();
        Ok(ListToolsResult::with_all_items(vec![
            Tool::new("echo", "Echo text", schema.clone()),
            Tool::new("delete_db", "Delete a database", schema.clone()),
            Tool::new("drop_table", "Drop a table", schema),
        ]))
    }

    async fn call_tool(
        &self,
        r: CallToolRequestParams,
        _c: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        self.calls.lock().unwrap().push(r.name.to_string());
        let text = r
            .arguments
            .as_ref()
            .and_then(|a| a.get("text"))
            .and_then(|t| t.as_str())
            .unwrap_or("done")
            .to_owned();
        Ok(CallToolResult::success(vec![ContentBlock::text(text)]).into())
    }
}

pub async fn start_fake_mcp() -> (SocketAddr, FakeMcp) {
    let server = FakeMcp::default();
    let s2 = server.clone();
    let service: StreamableHttpService<FakeMcp, LocalSessionManager> = StreamableHttpService::new(
        move || Ok(s2.clone()),
        Default::default(),
        StreamableHttpServerConfig::default(),
    );
    let app = Router::new().route_service("/mcp", service);
    let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = l.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(l, app).await.unwrap() });
    (addr, server)
}

pub struct TestGateway {
    pub addr: SocketAddr,
    /// OTLP/gRPC listener, when `GatewayOptions::grpc` is set.
    pub grpc_addr: Option<SocketAddr>,
    /// OTLP receiver state (counters, pending logs).
    pub otlp: Arc<undenia_gateway::otlp::Receiver>,
    pub admin_addr: SocketAddr,
    pub admin_token: String,
    pub token_key: [u8; 32],
    pub rec: Arc<Recorder>,
    pub stop: tokio_util::sync::CancellationToken,
    pub handle: tokio::task::JoinHandle<()>,
    pub dir: tempfile::TempDir,
    pub openai_key: String,
    pub anthropic_key: String,
}

impl TestGateway {
    pub fn token(&self, agent: &str, ttl: u64) -> String {
        let a = TokenAuthority::new(zeroize::Zeroizing::new(self.token_key), None, 3600);
        a.issue(agent, "Test agent", ttl, undenia_gateway::util::now_secs())
            .unwrap()
    }

    pub fn url(&self, path: &str) -> String {
        format!("http://{}{path}", self.addr)
    }

    pub fn admin_url(&self, path: &str) -> String {
        format!("http://{}{path}", self.admin_addr)
    }

    /// Stops the gateway and verifies the exported chain with the gateway's
    /// registered key.
    pub async fn stop_and_verify(self) -> (Report, Vec<undenia_format::Event>) {
        let (r, e, _kept) = self.stop_verify_keep().await;
        (r, e)
    }

    /// Like [`Self::stop_and_verify`], keeping the data directory alive.
    pub async fn stop_verify_keep(self) -> (Report, Vec<undenia_format::Event>, tempfile::TempDir) {
        self.stop.cancel();
        tokio::time::timeout(Duration::from_secs(20), self.handle)
            .await
            .unwrap()
            .unwrap();
        let export = self.rec.export().unwrap();
        let mut keys = TrustedKeys::new();
        keys.insert(self.rec.sensor(), self.rec.public_key());
        let report = verify_export(
            &export,
            VerifyOptions {
                trusted_keys: Some(keys),
                ..Default::default()
            },
        )
        .unwrap();
        let events = export
            .split(|b| *b == b'\n')
            .filter(|l| !l.is_empty())
            .filter_map(|l| match undenia_format::Line::parse(l).ok()? {
                undenia_format::Line::Event(e) => Some(e),
                _ => None,
            })
            .collect();
        (report, events, self.dir)
    }
}

pub struct GatewayOptions<'a> {
    pub provider: Option<SocketAddr>,
    pub mcp: Option<SocketAddr>,
    pub extra: &'a str,
    pub max_request_bytes: usize,
    pub approval_timeout_secs: u64,
    pub requests_per_minute: u32,
    pub burst: u32,
    pub response_timeout_secs: u64,
    pub openai_key: String,
    pub anthropic_key: String,
    /// Serve the OTLP/gRPC listener too.
    pub grpc: bool,
    /// More entries of `upstreams` (YAML list items, indented by two).
    pub upstreams: &'a str,
}

impl Default for GatewayOptions<'_> {
    fn default() -> Self {
        Self {
            openai_key: random_key("sk-test-"),
            anthropic_key: random_key("sk-ant-test-"),
            provider: None,
            mcp: None,
            extra: "",
            max_request_bytes: 1 << 20,
            approval_timeout_secs: 10,
            requests_per_minute: 6000,
            burst: 1000,
            response_timeout_secs: 10,
            grpc: false,
            upstreams: "",
        }
    }
}

pub const POLICY: &str = r#"
  policy:
    version: 1
    default: allow
    servers:
      fake:
        tools:
          echo: allow
          delete_db: require_approval
          "drop_*": deny
"#;

pub async fn start_gateway(opts: GatewayOptions<'_>) -> TestGateway {
    undenia_gateway::server::init_crypto();
    let dir = tempfile::tempdir().unwrap();
    let secrets = dir.path().join("secrets");
    std::fs::create_dir_all(&secrets).unwrap();
    let token_key = random_key32();
    let admin_token = random_key("adm_");
    let openai_key = opts.openai_key.clone();
    let anthropic_key = opts.anthropic_key.clone();
    let signing = write_secret(&secrets, "signing", &URL_SAFE_NO_PAD.encode(random_key32()));
    let tok = write_secret(&secrets, "token", &URL_SAFE_NO_PAD.encode(token_key));
    let adm = write_secret(&secrets, "admin", &admin_token);
    let body = write_secret(&secrets, "body", &URL_SAFE_NO_PAD.encode(random_key32()));
    let oai = write_secret(&secrets, "openai", &openai_key);
    let ant = write_secret(&secrets, "anthropic", &anthropic_key);
    let provider = opts
        .provider
        .map(|a| a.to_string())
        .unwrap_or("127.0.0.1:9".into());
    let mcp = match opts.mcp {
        Some(a) => {
            format!("mcp:\n  servers:\n    - name: fake\n      url: http://{a}/mcp\n{POLICY}")
        }
        None => format!("mcp:\n{POLICY}"),
    };
    let yaml = format!(
        r#"
listen: 127.0.0.1:0
admin_listen: 127.0.0.1:1
data_dir: {data}
identity:
  signing_key: {{ file: {signing} }}
auth:
  token_key: {{ file: {tok} }}
  max_token_ttl_secs: 3600
admin:
  token: {{ file: {adm} }}
limits:
  max_request_bytes: {max}
  response_timeout_secs: {rto}
  stream_idle_timeout_secs: 10
  requests_per_minute: {rpm}
  burst: {burst}
approvals:
  timeout_secs: {ato}
recording:
  body_key: {{ file: {body} }}
upstreams:
  - name: openai
    kind: openai
    base_url: http://{provider}
    api_key: {{ file: {oai} }}
  - name: anthropic
    kind: anthropic
    base_url: http://{provider}
    api_key: {{ file: {ant} }}
{upstreams}
{mcp}
{extra}
"#,
        data = dir.path().join("data").display(),
        max = opts.max_request_bytes,
        rto = opts.response_timeout_secs,
        rpm = opts.requests_per_minute,
        burst = opts.burst,
        ato = opts.approval_timeout_secs,
        extra = opts.extra,
        upstreams = opts.upstreams,
    );
    let cfg = Config::from_yaml(&yaml).unwrap();
    let gw = Gateway::build(cfg).unwrap();
    let rec = gw.state.rec.clone();
    let otlp = gw.state.otlp.clone();
    let stop = gw.stop.clone();
    let agent_l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let admin_l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = agent_l.local_addr().unwrap();
    let admin_addr = admin_l.local_addr().unwrap();
    let grpc_l = if opts.grpc {
        Some(tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap())
    } else {
        None
    };
    let grpc_addr = grpc_l.as_ref().map(|l| l.local_addr().unwrap());
    let handle =
        tokio::spawn(async move { gw.run_with_grpc(agent_l, admin_l, grpc_l).await.unwrap() });
    TestGateway {
        addr,
        grpc_addr,
        otlp,
        admin_addr,
        admin_token,
        token_key,
        rec,
        stop,
        handle,
        dir,
        openai_key,
        anthropic_key,
    }
}

pub fn kinds(events: &[undenia_format::Event]) -> Vec<String> {
    events.iter().map(|e| e.kind.to_string()).collect()
}

pub fn public_key_of(rec: &Recorder) -> PublicKey {
    rec.public_key()
}
