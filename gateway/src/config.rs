// SPDX-License-Identifier: Apache-2.0

//! Gateway configuration (YAML), strictly validated: unknown fields are
//! rejected and every limit is bounded.

use std::net::SocketAddr;
use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::error::ConfigError;
use crate::policy::PolicyFile;
use crate::redact::RedactionConfig;
use crate::secret::SecretRef;

/// Maximum size of a configuration or policy file.
pub const MAX_CONFIG_BYTES: u64 = 1 << 20;

/// Root of the configuration file.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// Address of the agent-facing listener (LLM proxy and MCP proxy).
    #[serde(default = "default_listen")]
    pub listen: SocketAddr,
    /// Address of the administration listener (approvals). Never expose it to
    /// agents; it should stay on loopback or a private network.
    #[serde(default = "default_admin_listen")]
    pub admin_listen: SocketAddr,
    /// Directory for the identity, the local journal and encrypted bodies.
    pub data_dir: PathBuf,
    /// Signing identity of the gateway.
    pub identity: IdentityConfig,
    /// Agent authentication.
    pub auth: AuthConfig,
    /// Administration API authentication.
    pub admin: AdminConfig,
    /// Request limits.
    #[serde(default)]
    pub limits: Limits,
    /// Model providers the gateway forwards to.
    #[serde(default)]
    pub upstreams: Vec<UpstreamConfig>,
    /// MCP proxy.
    #[serde(default)]
    pub mcp: McpConfig,
    /// Human approvals.
    #[serde(default)]
    pub approvals: ApprovalConfig,
    /// What is recorded and how.
    pub recording: RecordingConfig,
    /// Where evidence is sent.
    #[serde(default)]
    pub sink: SinkConfig,
    /// OTLP/HTTP trace receiver (`POST /v1/otlp/traces`).
    #[serde(default)]
    pub otlp: crate::otlp::OtlpConfig,
}

fn default_listen() -> SocketAddr {
    SocketAddr::from(([127, 0, 0, 1], 8787))
}

fn default_admin_listen() -> SocketAddr {
    SocketAddr::from(([127, 0, 0, 1], 8788))
}

/// Signing identity.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IdentityConfig {
    /// Ed25519 secret key (32-byte seed, base64url).
    pub signing_key: SecretRef,
}

/// Agent token settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AuthConfig {
    /// HMAC key for gateway tokens (32 bytes, base64url).
    pub token_key: SecretRef,
    /// Previous HMAC key, still accepted during a rotation.
    #[serde(default)]
    pub previous_token_key: Option<SecretRef>,
    /// Longest lifetime accepted for a token, in seconds.
    #[serde(default = "default_max_token_ttl")]
    pub max_token_ttl_secs: u64,
}

fn default_max_token_ttl() -> u64 {
    24 * 3600
}

/// Administration API settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AdminConfig {
    /// Bearer token of the administration API (at least 32 characters).
    pub token: SecretRef,
}

/// Request limits.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct Limits {
    /// Largest accepted request body.
    pub max_request_bytes: usize,
    /// Largest response body kept for storage; larger bodies are still
    /// forwarded and hashed, but not stored.
    pub max_capture_bytes: usize,
    /// TCP and TLS connection timeout to upstreams.
    pub connect_timeout_secs: u64,
    /// Time allowed for an upstream to send response headers.
    pub response_timeout_secs: u64,
    /// Longest silence allowed while streaming a response body.
    pub stream_idle_timeout_secs: u64,
    /// Requests per minute per agent.
    pub requests_per_minute: u32,
    /// Burst size per agent.
    pub burst: u32,
    /// Requests processed at the same time, all agents together.
    pub max_concurrent_requests: usize,
}

impl Default for Limits {
    fn default() -> Self {
        Self {
            max_request_bytes: 8 << 20,
            max_capture_bytes: 16 << 20,
            connect_timeout_secs: 10,
            response_timeout_secs: 300,
            stream_idle_timeout_secs: 120,
            requests_per_minute: 600,
            burst: 60,
            max_concurrent_requests: 256,
        }
    }
}

/// API dialect of an upstream.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum ProviderKind {
    /// OpenAI-compatible API (`/v1/chat/completions`, `/v1/responses`).
    Openai,
    /// Anthropic Messages API (`/v1/messages`).
    Anthropic,
    /// Any HTTP JSON API; the key header is configured explicitly.
    Generic,
}

impl ProviderKind {
    /// Name used in events.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Openai => "openai",
            Self::Anthropic => "anthropic",
            Self::Generic => "generic",
        }
    }
}

/// One model provider.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UpstreamConfig {
    /// Path prefix on the gateway: requests to `/<name>/...` go to this upstream.
    pub name: String,
    /// API dialect.
    pub kind: ProviderKind,
    /// Base URL, for example `https://api.openai.com`. HTTPS is required
    /// unless the host is loopback.
    pub base_url: String,
    /// Provider name recorded in events (defaults to `kind`).
    #[serde(default)]
    pub provider: Option<String>,
    /// Real provider API key, kept on the gateway.
    #[serde(default)]
    pub api_key: Option<SecretRef>,
    /// Header carrying the key (generic upstreams only).
    #[serde(default)]
    pub auth_header: Option<String>,
    /// Scheme prefix, for example `Bearer` (generic upstreams only).
    #[serde(default)]
    pub auth_scheme: Option<String>,
}

/// MCP proxy settings.
#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct McpConfig {
    /// Remote MCP servers proxied over Streamable HTTP at `/mcp/<name>`.
    #[serde(default)]
    pub servers: Vec<McpServerConfig>,
    /// Path of the tool policy file.
    #[serde(default)]
    pub policy_file: Option<PathBuf>,
    /// Inline tool policy (ignored when `policy_file` is set).
    #[serde(default)]
    pub policy: Option<PolicyFile>,
    /// Hostnames accepted in the `Host` header of MCP requests (DNS rebinding
    /// protection). Defaults to loopback names.
    #[serde(default)]
    pub allowed_hosts: Vec<String>,
}

/// A remote MCP server.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct McpServerConfig {
    /// Name used in events, policies and the URL path.
    pub name: String,
    /// Streamable HTTP endpoint of the upstream server.
    pub url: String,
    /// Bearer token sent to the upstream server.
    #[serde(default)]
    pub bearer: Option<SecretRef>,
}

/// Approval settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct ApprovalConfig {
    /// How long a call waits for a decision before it is denied.
    pub timeout_secs: u64,
    /// Calls waiting at the same time; more are denied at once.
    pub max_pending: usize,
    /// Webhook notified of each request.
    pub webhook: Option<WebhookConfig>,
}

impl Default for ApprovalConfig {
    fn default() -> Self {
        Self {
            timeout_secs: 300,
            max_pending: 256,
            webhook: None,
        }
    }
}

/// Approval webhook.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WebhookConfig {
    /// URL receiving `approval.requested` notifications. HTTPS unless loopback.
    pub url: String,
    /// HMAC-SHA256 key used to sign notifications.
    pub secret: SecretRef,
}

/// Recording settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecordingConfig {
    /// Store request and response bodies (encrypted). When false only their
    /// hashes are recorded.
    #[serde(default = "default_true")]
    pub store_bodies: bool,
    /// AES-256-GCM key for stored bodies (32 bytes, base64url). Required when
    /// `store_bodies` is true.
    #[serde(default)]
    pub body_key: Option<SecretRef>,
    /// Secret redaction before hashing and storage.
    #[serde(default)]
    pub redaction: RedactionConfig,
    /// Sign a checkpoint after this many events.
    #[serde(default = "default_checkpoint_events")]
    pub checkpoint_every_events: u64,
    /// Sign a checkpoint at least this often when new events exist.
    #[serde(default = "default_checkpoint_secs")]
    pub checkpoint_every_secs: u64,
    /// Lines kept in memory while the sink is unreachable.
    #[serde(default = "default_buffer_events")]
    pub buffer_max_lines: usize,
    /// Size at which the local journal file is rotated.
    #[serde(default = "default_journal_bytes")]
    pub journal_max_bytes: u64,
    /// Rotated journal files kept.
    #[serde(default = "default_journal_files")]
    pub journal_keep_files: usize,
}

fn default_true() -> bool {
    true
}
fn default_checkpoint_events() -> u64 {
    1000
}
fn default_checkpoint_secs() -> u64 {
    10
}
fn default_buffer_events() -> usize {
    100_000
}
fn default_journal_bytes() -> u64 {
    64 << 20
}
fn default_journal_files() -> usize {
    16
}

/// Evidence destination.
#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields, tag = "kind", rename_all = "snake_case")]
pub enum SinkConfig {
    /// Local journal only.
    #[default]
    None,
    /// Undenia ingestion over gRPC with mutual TLS.
    Grpc(GrpcSinkConfig),
    /// Undenia community server over HTTPS.
    Http(HttpSinkConfig),
}

/// gRPC ingestion sink.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GrpcSinkConfig {
    /// Endpoint, `https://host:port`.
    pub endpoint: String,
    /// CA bundle (PEM) that signs the ingestion server certificate.
    pub ca_file: PathBuf,
    /// Client certificate (PEM).
    pub cert_file: PathBuf,
    /// Client private key (PEM).
    pub key_file: PathBuf,
    /// TLS server name, if it differs from the endpoint host.
    #[serde(default)]
    pub domain: Option<String>,
}

/// Community server sink.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HttpSinkConfig {
    /// Ingestion URL, for example `https://undenia.example/api/v1/ingest`.
    pub url: String,
    /// Bearer token of the gateway on the community server.
    pub token: SecretRef,
}

impl Config {
    /// Reads and validates a configuration file.
    pub fn load(path: &Path) -> Result<Self, ConfigError> {
        let text = read_bounded(path)?;
        let mut cfg: Config = parse_yaml(&text, path)?;
        if let Some(p) = &cfg.mcp.policy_file {
            let p = if p.is_relative() {
                path.parent().unwrap_or(Path::new(".")).join(p)
            } else {
                p.clone()
            };
            cfg.mcp.policy = Some(PolicyFile::load(&p)?);
        }
        cfg.validate()?;
        Ok(cfg)
    }

    /// Parses and validates a configuration from text (used in tests).
    pub fn from_yaml(text: &str) -> Result<Self, ConfigError> {
        let cfg: Config = parse_yaml(text, Path::new("<inline>"))?;
        cfg.validate()?;
        Ok(cfg)
    }

    /// Checks every value.
    pub fn validate(&self) -> Result<(), ConfigError> {
        self.identity.signing_key.validate("identity.signing_key")?;
        self.auth.token_key.validate("auth.token_key")?;
        if let Some(p) = &self.auth.previous_token_key {
            p.validate("auth.previous_token_key")?;
        }
        if !(60..=30 * 24 * 3600).contains(&self.auth.max_token_ttl_secs) {
            return Err(ConfigError::invalid(
                "auth.max_token_ttl_secs must be between 60 and 2592000",
            ));
        }
        self.admin.token.validate("admin.token")?;
        if self.listen == self.admin_listen {
            return Err(ConfigError::invalid(
                "listen and admin_listen must be different",
            ));
        }
        if let Some(g) = self.otlp.grpc_listen {
            if g == self.listen || g == self.admin_listen {
                return Err(ConfigError::invalid(
                    "otlp.grpc_listen must differ from listen and admin_listen",
                ));
            }
        }
        let l = &self.limits;
        bounded(
            "limits.max_request_bytes",
            l.max_request_bytes as u64,
            1024,
            256 << 20,
        )?;
        bounded(
            "limits.max_capture_bytes",
            l.max_capture_bytes as u64,
            1024,
            256 << 20,
        )?;
        bounded(
            "limits.connect_timeout_secs",
            l.connect_timeout_secs,
            1,
            120,
        )?;
        bounded(
            "limits.response_timeout_secs",
            l.response_timeout_secs,
            1,
            3600,
        )?;
        bounded(
            "limits.stream_idle_timeout_secs",
            l.stream_idle_timeout_secs,
            1,
            3600,
        )?;
        bounded(
            "limits.requests_per_minute",
            u64::from(l.requests_per_minute),
            1,
            1_000_000,
        )?;
        bounded("limits.burst", u64::from(l.burst), 1, 100_000)?;
        bounded(
            "limits.max_concurrent_requests",
            l.max_concurrent_requests as u64,
            1,
            100_000,
        )?;

        self.otlp.validate()?;

        let mut names = std::collections::BTreeSet::new();
        for u in &self.upstreams {
            validate_name(&u.name, "upstreams[].name")?;
            if matches!(u.name.as_str(), "mcp" | "_undenia" | "healthz") {
                return Err(ConfigError::invalid(format!(
                    "upstream name `{}` is reserved",
                    u.name
                )));
            }
            if !names.insert(u.name.clone()) {
                return Err(ConfigError::invalid(format!(
                    "duplicate upstream `{}`",
                    u.name
                )));
            }
            validate_url(&u.base_url, "upstreams[].base_url")?;
            if let Some(k) = &u.api_key {
                k.validate("upstreams[].api_key")?;
            }
            if let Some(p) = &u.provider {
                validate_name(p, "upstreams[].provider")?;
            }
            match u.kind {
                ProviderKind::Generic => {
                    if u.api_key.is_some() && u.auth_header.is_none() {
                        return Err(ConfigError::invalid(
                            "generic upstreams with an api_key need auth_header",
                        ));
                    }
                    if let Some(h) = &u.auth_header {
                        http::HeaderName::from_bytes(h.as_bytes()).map_err(|_| {
                            ConfigError::invalid("upstreams[].auth_header is not a header name")
                        })?;
                    }
                    if let Some(s) = &u.auth_scheme {
                        if s.is_empty()
                            || s.len() > 32
                            || !s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
                        {
                            return Err(ConfigError::invalid("upstreams[].auth_scheme is invalid"));
                        }
                    }
                }
                _ => {
                    if u.auth_header.is_some() || u.auth_scheme.is_some() {
                        return Err(ConfigError::invalid(
                            "auth_header and auth_scheme are only for generic upstreams",
                        ));
                    }
                }
            }
        }

        let mut mcp_names = std::collections::BTreeSet::new();
        for s in &self.mcp.servers {
            validate_name(&s.name, "mcp.servers[].name")?;
            if !mcp_names.insert(s.name.clone()) {
                return Err(ConfigError::invalid(format!(
                    "duplicate MCP server `{}`",
                    s.name
                )));
            }
            validate_url(&s.url, "mcp.servers[].url")?;
            if let Some(b) = &s.bearer {
                b.validate("mcp.servers[].bearer")?;
            }
        }
        if let Some(p) = &self.mcp.policy {
            p.validate()?;
        }

        bounded(
            "approvals.timeout_secs",
            self.approvals.timeout_secs,
            1,
            24 * 3600,
        )?;
        bounded(
            "approvals.max_pending",
            self.approvals.max_pending as u64,
            1,
            100_000,
        )?;
        if let Some(w) = &self.approvals.webhook {
            validate_url(&w.url, "approvals.webhook.url")?;
            w.secret.validate("approvals.webhook.secret")?;
        }

        let r = &self.recording;
        if r.store_bodies {
            match &r.body_key {
                Some(k) => k.validate("recording.body_key")?,
                None => {
                    return Err(ConfigError::invalid(
                        "recording.body_key is required when store_bodies is true \
                         (bodies are never stored in clear)",
                    ))
                }
            }
        }
        r.redaction.validate()?;
        bounded(
            "recording.checkpoint_every_events",
            r.checkpoint_every_events,
            1,
            1000,
        )?;
        bounded(
            "recording.checkpoint_every_secs",
            r.checkpoint_every_secs,
            1,
            10,
        )?;
        bounded(
            "recording.buffer_max_lines",
            r.buffer_max_lines as u64,
            16,
            10_000_000,
        )?;
        bounded(
            "recording.journal_max_bytes",
            r.journal_max_bytes,
            1 << 20,
            1 << 40,
        )?;
        bounded(
            "recording.journal_keep_files",
            r.journal_keep_files as u64,
            1,
            100_000,
        )?;

        match &self.sink {
            SinkConfig::None => {}
            SinkConfig::Grpc(g) => {
                if !g.endpoint.starts_with("https://") {
                    return Err(ConfigError::invalid("sink.endpoint must use https (mTLS)"));
                }
            }
            SinkConfig::Http(h) => {
                validate_url(&h.url, "sink.url")?;
                h.token.validate("sink.token")?;
            }
        }
        Ok(())
    }
}

/// Reads a file of at most [`MAX_CONFIG_BYTES`].
pub(crate) fn read_bounded(path: &Path) -> Result<String, ConfigError> {
    let io = |source| ConfigError::Io {
        path: path.display().to_string(),
        source,
    };
    let meta = std::fs::metadata(path).map_err(io)?;
    if meta.len() > MAX_CONFIG_BYTES {
        return Err(ConfigError::invalid(format!(
            "{} is larger than {} bytes",
            path.display(),
            MAX_CONFIG_BYTES
        )));
    }
    std::fs::read_to_string(path).map_err(io)
}

/// Parses YAML with the parser's resource budget enabled.
pub(crate) fn parse_yaml<T: serde::de::DeserializeOwned>(
    text: &str,
    path: &Path,
) -> Result<T, ConfigError> {
    serde_saphyr::from_str(text).map_err(|e| ConfigError::Yaml {
        path: path.display().to_string(),
        message: e.to_string(),
    })
}

fn bounded(name: &str, v: u64, min: u64, max: u64) -> Result<(), ConfigError> {
    if v < min || v > max {
        return Err(ConfigError::invalid(format!(
            "{name} must be between {min} and {max}"
        )));
    }
    Ok(())
}

/// Validates a short identifier: 1–64 bytes of `a-z`, `0-9`, `_`, `-`, `.`.
pub fn validate_name(s: &str, what: &str) -> Result<(), ConfigError> {
    if is_valid_name(s) {
        Ok(())
    } else {
        Err(ConfigError::invalid(format!(
            "{what} must be 1-64 characters of a-z, 0-9, '_', '-', '.'"
        )))
    }
}

/// Whether `s` is 1–64 bytes of `a-z`, `0-9`, `_`, `-`, `.`, not starting with `.`.
pub fn is_valid_name(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 64
        && !s.starts_with('.')
        && s.bytes().all(|b| {
            b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-' | b'.')
        })
}

/// Requires `https://`, or `http://` to a loopback host.
pub fn validate_url(s: &str, what: &str) -> Result<(), ConfigError> {
    let uri: http::Uri = s
        .parse()
        .map_err(|_| ConfigError::invalid(format!("{what} is not a valid URL")))?;
    let host = uri
        .host()
        .ok_or_else(|| ConfigError::invalid(format!("{what} has no host")))?;
    match uri.scheme_str() {
        Some("https") => Ok(()),
        Some("http") if is_loopback_host(host) => Ok(()),
        Some("http") => Err(ConfigError::invalid(format!(
            "{what} must use https (plain http is only allowed to loopback)"
        ))),
        _ => Err(ConfigError::invalid(format!(
            "{what} must be an http(s) URL"
        ))),
    }
}

fn is_loopback_host(host: &str) -> bool {
    let h = host.trim_start_matches('[').trim_end_matches(']');
    h == "localhost"
        || h.parse::<std::net::IpAddr>()
            .map(|ip| ip.is_loopback())
            .unwrap_or(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    pub(crate) const MINIMAL: &str = r#"
data_dir: /tmp/undenia-gw
identity:
  signing_key: { env: UNDENIA_GATEWAY_SIGNING_KEY }
auth:
  token_key: { env: UNDENIA_GATEWAY_TOKEN_KEY }
admin:
  token: { env: UNDENIA_GATEWAY_ADMIN_TOKEN }
recording:
  body_key: { env: UNDENIA_GATEWAY_BODY_KEY }
upstreams:
  - name: openai
    kind: openai
    base_url: https://api.openai.com
    api_key: { env: OPENAI_API_KEY }
  - name: anthropic
    kind: anthropic
    base_url: https://api.anthropic.com
    api_key: { env: ANTHROPIC_API_KEY }
"#;

    #[test]
    fn parses_minimal() {
        let c = Config::from_yaml(MINIMAL).unwrap();
        assert_eq!(c.upstreams.len(), 2);
        assert_eq!(c.limits.max_request_bytes, 8 << 20);
        assert!(matches!(c.sink, SinkConfig::None));
    }

    #[test]
    fn rejects_unknown_fields() {
        let y = format!("{MINIMAL}\nunknown_field: 1\n");
        assert!(Config::from_yaml(&y).is_err());
    }

    #[test]
    fn rejects_plain_http_upstream() {
        let y = MINIMAL.replace("https://api.openai.com", "http://api.openai.com");
        assert!(Config::from_yaml(&y).is_err());
        let y = MINIMAL.replace("https://api.openai.com", "http://127.0.0.1:9000");
        assert!(Config::from_yaml(&y).is_ok());
    }

    #[test]
    fn requires_body_key_when_storing() {
        let y = MINIMAL.replace(
            "recording:\n  body_key: { env: UNDENIA_GATEWAY_BODY_KEY }",
            "recording:\n  store_bodies: true",
        );
        assert!(Config::from_yaml(&y).is_err());
        let y = MINIMAL.replace(
            "recording:\n  body_key: { env: UNDENIA_GATEWAY_BODY_KEY }",
            "recording:\n  store_bodies: false",
        );
        assert!(Config::from_yaml(&y).is_ok());
    }

    #[test]
    fn rejects_duplicate_and_reserved_names() {
        let y = MINIMAL.replace("name: anthropic", "name: openai");
        assert!(Config::from_yaml(&y).is_err());
        let y = MINIMAL.replace("name: anthropic", "name: mcp");
        assert!(Config::from_yaml(&y).is_err());
    }

    #[test]
    fn checkpoint_interval_is_bounded_by_spec() {
        let y = MINIMAL.replace(
            "recording:\n",
            "recording:\n  checkpoint_every_events: 5000\n",
        );
        assert!(Config::from_yaml(&y).is_err());
    }

    #[test]
    fn names() {
        assert!(is_valid_name("openai"));
        assert!(is_valid_name("fs.local-1"));
        assert!(!is_valid_name("Open"));
        assert!(!is_valid_name(""));
        assert!(!is_valid_name(".hidden"));
        assert!(!is_valid_name("a/b"));
    }
}
