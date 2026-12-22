// SPDX-License-Identifier: Apache-2.0

//! Server configuration, read from a TOML file.
//!
//! Every setting has a safe default; unknown keys are rejected so that a typo
//! never silently disables a protection. The configuration holds no secrets:
//! TLS private keys are referenced by path.

use std::collections::BTreeMap;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};

use serde::Deserialize;
use thiserror::Error;

/// A configuration problem.
#[derive(Debug, Error)]
pub enum ConfigError {
    /// The file could not be read.
    #[error("cannot read configuration file {path}: {source}")]
    Read {
        /// File path.
        path: PathBuf,
        /// Cause.
        source: std::io::Error,
    },
    /// The file is not valid TOML or has unknown or ill-typed keys.
    #[error("invalid configuration: {0}")]
    Parse(String),
    /// A value is out of range or unsafe.
    #[error("invalid configuration: {0}")]
    Invalid(String),
}

/// Largest configuration file accepted.
const MAX_CONFIG_BYTES: u64 = 1 << 20;

/// Complete server configuration.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct Config {
    /// Directory holding the SQLite database, generated TLS material and the
    /// first-run setup token. Must not be shared with other software.
    pub data_dir: PathBuf,
    /// Web interface and REST API.
    pub http: HttpConfig,
    /// gRPC ingestion for sensors and gateways.
    pub grpc: GrpcConfig,
    /// TLS for both listeners.
    pub tls: TlsConfig,
    /// User authentication.
    pub auth: AuthConfig,
    /// Ingestion limits.
    pub ingest: IngestConfig,
    /// Retention of events.
    pub retention: RetentionConfig,
    /// Detection rules.
    pub rules: RulesConfig,
    /// Built-in integrity alerts.
    pub alerts: AlertsConfig,
    /// Human approvals for the gateway.
    pub approvals: ApprovalsConfig,
    /// Optional OpenTimestamps anchoring.
    pub anchoring: AnchoringConfig,
    /// Logging.
    pub log: LogConfig,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            data_dir: PathBuf::from("/var/lib/undenia"),
            http: HttpConfig::default(),
            grpc: GrpcConfig::default(),
            tls: TlsConfig::default(),
            auth: AuthConfig::default(),
            ingest: IngestConfig::default(),
            retention: RetentionConfig::default(),
            rules: RulesConfig::default(),
            alerts: AlertsConfig::default(),
            approvals: ApprovalsConfig::default(),
            anchoring: AnchoringConfig::default(),
            log: LogConfig::default(),
        }
    }
}

/// HTTP listener settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct HttpConfig {
    /// Address and port of the web interface and REST API.
    pub listen: SocketAddr,
    /// Largest accepted ingestion request body, in bytes.
    pub max_ingest_body_bytes: usize,
    /// Largest accepted body for other API requests, in bytes.
    pub max_api_body_bytes: usize,
    /// Per-request timeout, in seconds.
    pub request_timeout_secs: u64,
}

impl Default for HttpConfig {
    fn default() -> Self {
        Self {
            listen: SocketAddr::from(([127, 0, 0, 1], 8443)),
            max_ingest_body_bytes: 8 << 20,
            max_api_body_bytes: 64 << 10,
            request_timeout_secs: 60,
        }
    }
}

/// When sensors must present a client certificate on the gRPC listener.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ClientAuth {
    /// Only bearer tokens are accepted.
    Off,
    /// A client certificate issued at enrolment, or a bearer token.
    Optional,
    /// A client certificate issued at enrolment is mandatory.
    Required,
}

/// gRPC listener settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct GrpcConfig {
    /// Whether the gRPC listener runs.
    pub enabled: bool,
    /// Address and port of the gRPC listener.
    pub listen: SocketAddr,
    /// Client certificate policy.
    pub client_auth: ClientAuth,
}

impl Default for GrpcConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            listen: SocketAddr::from(([127, 0, 0, 1], 7443)),
            client_auth: ClientAuth::Optional,
        }
    }
}

/// Where the server certificate comes from.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum TlsMode {
    /// A private CA and a server certificate are generated in `data_dir/tls`.
    Auto,
    /// `cert_file` and `key_file` (PEM) are used.
    Files,
    /// Plain HTTP and gRPC. Only allowed on loopback addresses, behind a
    /// TLS-terminating reverse proxy on the same machine.
    Off,
}

/// TLS settings. Only TLS 1.3 is offered.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct TlsConfig {
    /// Certificate source.
    pub mode: TlsMode,
    /// PEM certificate chain (mode `files`).
    pub cert_file: Option<PathBuf>,
    /// PEM private key (mode `files`).
    pub key_file: Option<PathBuf>,
    /// Names and addresses in the generated server certificate (mode `auto`).
    pub hostnames: Vec<String>,
}

impl Default for TlsConfig {
    fn default() -> Self {
        Self {
            mode: TlsMode::Auto,
            cert_file: None,
            key_file: None,
            hostnames: vec!["localhost".into(), "127.0.0.1".into(), "::1".into()],
        }
    }
}

/// Authentication settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct AuthConfig {
    /// A session ends after this many minutes without a request.
    pub session_idle_minutes: u64,
    /// A session ends after this many hours, whatever the activity.
    pub session_max_hours: u64,
    /// Longest lifetime of an API token, in days.
    pub api_token_max_days: u64,
    /// Lifetime of a sensor enrolment token, in minutes.
    pub enrollment_token_minutes: u64,
    /// Failed logins allowed per username or address within 15 minutes.
    pub max_failed_logins: u32,
}

impl Default for AuthConfig {
    fn default() -> Self {
        Self {
            session_idle_minutes: 30,
            session_max_hours: 12,
            api_token_max_days: 90,
            enrollment_token_minutes: 60,
            max_failed_logins: 10,
        }
    }
}

/// Ingestion limits.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct IngestConfig {
    /// Most events plus checkpoints in one batch.
    pub max_batch_items: usize,
    /// Largest gRPC message, in bytes.
    pub max_message_bytes: usize,
}

impl Default for IngestConfig {
    fn default() -> Self {
        Self {
            max_batch_items: 10_000,
            max_message_bytes: 8 << 20,
        }
    }
}

/// Event retention.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct RetentionConfig {
    /// Events received more than this many days ago are purged, only up to
    /// a signed checkpoint so that what remains stays verifiable. `0` keeps
    /// everything forever.
    pub days: u64,
}

impl Default for RetentionConfig {
    fn default() -> Self {
        Self { days: 30 }
    }
}

/// Detection rules.
#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct RulesConfig {
    /// Directory of YAML rules (for example a checkout of `undenia/rules`).
    /// Read at start-up, recursively.
    pub dir: Option<PathBuf>,
    /// Deployment settings exposed to rules as `context.*`.
    pub context: BTreeMap<String, toml::Value>,
}

/// Built-in alerts about the evidence itself.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct AlertsConfig {
    /// Alert when an enrolled sensor sends nothing for this many minutes
    /// (`0` disables the check).
    pub sensor_silence_minutes: u64,
}

impl Default for AlertsConfig {
    fn default() -> Self {
        Self {
            sensor_silence_minutes: 10,
        }
    }
}

/// Human approvals.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct ApprovalsConfig {
    /// A pending approval expires (and counts as denied) after this many minutes.
    pub timeout_minutes: u64,
}

impl Default for ApprovalsConfig {
    fn default() -> Self {
        Self {
            timeout_minutes: 15,
        }
    }
}

/// OpenTimestamps anchoring.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct AnchoringConfig {
    /// Disabled by default: enabling it sends one SHA-256 digest per interval
    /// to public calendar servers, and nothing else.
    pub enabled: bool,
    /// Minutes between two anchors (when there are new checkpoints).
    pub interval_minutes: u64,
    /// Calendar servers (HTTPS only).
    pub calendars: Vec<String>,
}

impl Default for AnchoringConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            interval_minutes: 60,
            calendars: vec![
                "https://alice.btc.calendar.opentimestamps.org".into(),
                "https://bob.btc.calendar.opentimestamps.org".into(),
                "https://finney.calendar.eternitywall.com".into(),
            ],
        }
    }
}

/// Logging.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct LogConfig {
    /// `tracing` filter, e.g. `info` or `undenia_server=debug`.
    pub level: String,
}

impl Default for LogConfig {
    fn default() -> Self {
        Self {
            level: "info".into(),
        }
    }
}

impl Config {
    /// Reads and validates a configuration file.
    pub fn load(path: &Path) -> Result<Self, ConfigError> {
        let read = |source| ConfigError::Read {
            path: path.to_path_buf(),
            source,
        };
        let meta = std::fs::metadata(path).map_err(read)?;
        if meta.len() > MAX_CONFIG_BYTES {
            return Err(ConfigError::Invalid(
                "configuration file is too large".into(),
            ));
        }
        let text = std::fs::read_to_string(path).map_err(read)?;
        Self::parse(&text)
    }

    /// Parses and validates configuration text.
    pub fn parse(text: &str) -> Result<Self, ConfigError> {
        let cfg: Config = toml::from_str(text).map_err(|e| ConfigError::Parse(e.to_string()))?;
        cfg.validate()?;
        Ok(cfg)
    }

    /// Checks ranges and refuses unsafe combinations.
    pub fn validate(&self) -> Result<(), ConfigError> {
        let bad = |m: &str| Err(ConfigError::Invalid(m.to_string()));
        if self.tls.mode == TlsMode::Off {
            if !self.http.listen.ip().is_loopback() {
                return bad("tls.mode = \"off\" is only allowed when http.listen is a loopback address; put a TLS reverse proxy in front");
            }
            if self.grpc.enabled && !self.grpc.listen.ip().is_loopback() {
                return bad(
                    "tls.mode = \"off\" is only allowed when grpc.listen is a loopback address",
                );
            }
            if self.grpc.enabled && self.grpc.client_auth == ClientAuth::Required {
                return bad("grpc.client_auth = \"required\" needs TLS");
            }
        }
        if self.tls.mode == TlsMode::Files
            && (self.tls.cert_file.is_none() || self.tls.key_file.is_none())
        {
            return bad("tls.mode = \"files\" needs tls.cert_file and tls.key_file");
        }
        if self.tls.mode == TlsMode::Auto && self.tls.hostnames.is_empty() {
            return bad("tls.hostnames must not be empty");
        }
        if self.grpc.enabled && self.grpc.listen == self.http.listen {
            return bad("grpc.listen and http.listen must differ");
        }
        if !(1..=24 * 60).contains(&self.auth.session_idle_minutes) {
            return bad("auth.session_idle_minutes must be between 1 and 1440");
        }
        if !(1..=24 * 7).contains(&self.auth.session_max_hours) {
            return bad("auth.session_max_hours must be between 1 and 168");
        }
        if !(1..=365).contains(&self.auth.api_token_max_days) {
            return bad("auth.api_token_max_days must be between 1 and 365");
        }
        if !(1..=7 * 24 * 60).contains(&self.auth.enrollment_token_minutes) {
            return bad("auth.enrollment_token_minutes must be between 1 and 10080");
        }
        if !(1..=1000).contains(&self.auth.max_failed_logins) {
            return bad("auth.max_failed_logins must be between 1 and 1000");
        }
        if !(1..=100_000).contains(&self.ingest.max_batch_items) {
            return bad("ingest.max_batch_items must be between 1 and 100000");
        }
        if !(64 << 10..=64 << 20).contains(&self.ingest.max_message_bytes) {
            return bad("ingest.max_message_bytes must be between 64 KiB and 64 MiB");
        }
        if !(64 << 10..=64 << 20).contains(&self.http.max_ingest_body_bytes) {
            return bad("http.max_ingest_body_bytes must be between 64 KiB and 64 MiB");
        }
        if !(1 << 10..=1 << 20).contains(&self.http.max_api_body_bytes) {
            return bad("http.max_api_body_bytes must be between 1 KiB and 1 MiB");
        }
        if !(1..=3600).contains(&self.http.request_timeout_secs) {
            return bad("http.request_timeout_secs must be between 1 and 3600");
        }
        if self.retention.days > 36_500 {
            return bad("retention.days must be at most 36500");
        }
        if !(1..=7 * 24 * 60).contains(&self.approvals.timeout_minutes) {
            return bad("approvals.timeout_minutes must be between 1 and 10080");
        }
        if self.alerts.sensor_silence_minutes > 7 * 24 * 60 {
            return bad("alerts.sensor_silence_minutes must be at most 10080");
        }
        if self.anchoring.enabled {
            if !(10..=7 * 24 * 60).contains(&self.anchoring.interval_minutes) {
                return bad("anchoring.interval_minutes must be between 10 and 10080");
            }
            if self.anchoring.calendars.is_empty() {
                return bad("anchoring.calendars must not be empty");
            }
            if self
                .anchoring
                .calendars
                .iter()
                .any(|c| !c.starts_with("https://") || c.len() > 256)
            {
                return bad("anchoring.calendars must be https:// URLs");
            }
            if !cfg!(feature = "opentimestamps") {
                return bad("this build has no OpenTimestamps support");
            }
        }
        Ok(())
    }

    /// Path of the SQLite database.
    pub fn database_path(&self) -> PathBuf {
        self.data_dir.join("undenia.db")
    }

    /// Directory of generated TLS material.
    pub fn tls_dir(&self) -> PathBuf {
        self.data_dir.join("tls")
    }

    /// `[rules.context]` as a JSON object, for rule evaluation.
    pub fn rules_context(&self) -> serde_json::Map<String, serde_json::Value> {
        self.rules
            .context
            .iter()
            .map(|(k, v)| (k.clone(), toml_to_json(v)))
            .collect()
    }
}

fn toml_to_json(v: &toml::Value) -> serde_json::Value {
    use serde_json::Value as J;
    match v {
        toml::Value::String(s) => J::String(s.clone()),
        toml::Value::Integer(i) => J::from(*i),
        // Floats are carried as strings, like in events (SPEC §3).
        toml::Value::Float(f) => J::String(f.to_string()),
        toml::Value::Boolean(b) => J::Bool(*b),
        toml::Value::Datetime(d) => J::String(d.to_string()),
        toml::Value::Array(a) => J::Array(a.iter().map(toml_to_json).collect()),
        toml::Value::Table(t) => J::Object(
            t.iter()
                .map(|(k, v)| (k.clone(), toml_to_json(v)))
                .collect(),
        ),
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;

    #[test]
    fn defaults_are_valid_and_safe() {
        let c = Config::parse("").unwrap();
        assert_eq!(c.tls.mode, TlsMode::Auto);
        assert!(c.http.listen.ip().is_loopback());
        assert!(!c.anchoring.enabled);
        assert_eq!(c.grpc.client_auth, ClientAuth::Optional);
    }

    #[test]
    fn unknown_keys_are_rejected() {
        assert!(Config::parse("[http]\nlisten_typo = \"x\"").is_err());
        assert!(Config::parse("unknown = 1").is_err());
    }

    #[test]
    fn plain_http_only_on_loopback() {
        let ok = "[tls]\nmode = \"off\"\n";
        assert!(Config::parse(ok).is_ok());
        let bad = "[tls]\nmode = \"off\"\n[http]\nlisten = \"0.0.0.0:8443\"\n";
        assert!(Config::parse(bad).is_err());
        let bad2 = "[tls]\nmode = \"off\"\n[grpc]\nclient_auth = \"required\"\n";
        assert!(Config::parse(bad2).is_err());
    }

    #[test]
    fn ranges_are_checked() {
        assert!(Config::parse("[auth]\nsession_idle_minutes = 0").is_err());
        assert!(Config::parse("[auth]\napi_token_max_days = 1000").is_err());
        assert!(Config::parse("[ingest]\nmax_batch_items = 0").is_err());
        assert!(Config::parse("[tls]\nmode = \"files\"").is_err());
        assert!(
            Config::parse("[anchoring]\nenabled = true\ncalendars = [\"http://insecure\"]")
                .is_err()
        );
    }

    #[test]
    fn rules_context_is_json() {
        let c = Config::parse(
            "[rules.context]\nagent_log_paths = [\"/var/log/a/\"]\nlimit = 3\nratio = 0.5\n",
        )
        .unwrap();
        let ctx = c.rules_context();
        assert_eq!(ctx["agent_log_paths"], serde_json::json!(["/var/log/a/"]));
        assert_eq!(ctx["limit"], serde_json::json!(3));
        assert_eq!(ctx["ratio"], serde_json::json!("0.5"));
    }
}

#[cfg(test)]
mod retention_default_tests {
    use super::RetentionConfig;

    #[test]
    fn default_retention_is_30_days() {
        assert_eq!(RetentionConfig::default().days, 30);
    }
}
