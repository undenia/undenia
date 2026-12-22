// SPDX-License-Identifier: Apache-2.0

//! Sensor configuration (TOML).
//!
//! Unknown keys are rejected, every size and interval is bounded, and the
//! combination of upload settings is checked (for instance, the platform mode
//! requires mutual TLS).

use std::net::SocketAddr;
use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::error::{Result, SensorError};
use crate::journal::JournalLimits;
use crate::rules::{AgentRule, RuleSet};

/// Maximum size of the configuration file.
pub const MAX_CONFIG_BYTES: u64 = 1024 * 1024;

/// Top-level configuration.
#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
#[serde(deny_unknown_fields, default)]
pub struct Config {
    /// Identity and state.
    pub sensor: SensorSection,
    /// Local buffer.
    pub buffer: BufferSection,
    /// Checkpoint cadence.
    pub chain: ChainSection,
    /// Health reports.
    pub health: HealthSection,
    /// Upload destination.
    pub upload: UploadSection,
    /// Local SDK socket.
    pub sdk: SdkSection,
    /// Prometheus endpoint.
    pub metrics: MetricsSection,
    /// Agent recognition.
    pub agents: AgentsSection,
    /// Capture filtering.
    pub capture: CaptureSection,
    /// Settings of the platform capture layer (e.g. `[platform]` of the
    /// Linux sensor), validated by that layer.
    pub platform: toml::Table,
}

/// `[sensor]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct SensorSection {
    /// Directory for the sensor id, keys and buffer.
    pub state_dir: PathBuf,
    /// Signing key file. Default: `<state_dir>/keys/sensor.key`. When the
    /// `CREDENTIALS_DIRECTORY` environment variable is set (systemd
    /// `LoadCredential=`), `sensor.key` is read from there first.
    pub key_file: Option<PathBuf>,
    /// Host name written in `sensor.started`. Default: the system host name.
    pub host: Option<String>,
}

impl Default for SensorSection {
    fn default() -> Self {
        Self {
            state_dir: PathBuf::from("/var/lib/undenia"),
            key_file: None,
            host: None,
        }
    }
}

/// `[buffer]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct BufferSection {
    /// Directory of the journal. Default: `<state_dir>/buffer`.
    pub dir: Option<PathBuf>,
    /// Encryption key file. Default: `<state_dir>/keys/buffer.key`.
    pub key_file: Option<PathBuf>,
    /// Maximum size on disk (bytes). 16 MiB to 64 GiB.
    pub max_bytes: u64,
    /// Segment size (bytes). 64 KiB to 256 MiB.
    pub segment_bytes: u64,
    /// Capacity of the in-memory queue between capture and chain.
    pub queue_capacity: usize,
}

impl Default for BufferSection {
    fn default() -> Self {
        let l = JournalLimits::default();
        Self {
            dir: None,
            key_file: None,
            max_bytes: l.max_bytes,
            segment_bytes: l.segment_bytes,
            queue_capacity: 65_536,
        }
    }
}

/// `[chain]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct ChainSection {
    /// Sign a checkpoint at least every N events (1 to 1000, SPEC §5).
    pub checkpoint_every_events: u64,
    /// Sign a checkpoint at least every N seconds when there are new events
    /// (1 to 10, SPEC §5).
    pub checkpoint_every_secs: u64,
}

impl Default for ChainSection {
    fn default() -> Self {
        Self {
            checkpoint_every_events: 1000,
            checkpoint_every_secs: 10,
        }
    }
}

/// `[health]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct HealthSection {
    /// Interval of `sensor.health` events (heartbeat), 5 to 300 seconds.
    pub interval_secs: u64,
}

impl Default for HealthSection {
    fn default() -> Self {
        Self { interval_secs: 30 }
    }
}

/// Where events go.
#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum UploadMode {
    /// Undenia platform ingestion over gRPC with mutual TLS.
    #[default]
    Platform,
    /// Self-hosted community server over gRPC (TLS, or plaintext on loopback).
    Community,
    /// JSON Lines export files in a local directory.
    File,
    /// Keep everything in the local buffer.
    None,
}

/// `[upload]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct UploadSection {
    /// Destination.
    pub mode: UploadMode,
    /// gRPC endpoint, e.g. `https://ingest.undenia.com:443`.
    pub endpoint: Option<String>,
    /// CA bundle that signs the server certificate (PEM).
    pub ca_file: Option<PathBuf>,
    /// Client certificate chain (PEM) for mutual TLS.
    pub cert_file: Option<PathBuf>,
    /// Client private key (PEM) for mutual TLS; mode 0600.
    pub key_file: Option<PathBuf>,
    /// TLS server name, when it differs from the endpoint host.
    pub server_name: Option<String>,
    /// Directory of export files (`file` mode).
    pub dir: Option<PathBuf>,
    /// Maximum events per batch (1 to 10000).
    pub batch_max_events: usize,
    /// Maximum unacknowledged events in flight (batch size to 1000000).
    pub max_in_flight: u64,
    /// Initial reconnection delay (ms).
    pub backoff_min_ms: u64,
    /// Maximum reconnection delay (ms).
    pub backoff_max_ms: u64,
    /// Connection and acknowledgement timeout (seconds).
    pub timeout_secs: u64,
}

impl Default for UploadSection {
    fn default() -> Self {
        Self {
            mode: UploadMode::Platform,
            endpoint: None,
            ca_file: None,
            cert_file: None,
            key_file: None,
            server_name: None,
            dir: None,
            batch_max_events: 500,
            max_in_flight: 20_000,
            backoff_min_ms: 500,
            backoff_max_ms: 60_000,
            timeout_secs: 15,
        }
    }
}

/// `[sdk]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct SdkSection {
    /// Listen on the local SDK socket.
    pub enabled: bool,
    /// Socket path.
    pub socket: PathBuf,
    /// Group allowed to connect (socket mode 0660). Name or numeric id.
    pub group: String,
    /// Only accept these user ids (empty: any member of the group).
    pub allowed_uids: Vec<u32>,
    /// Maximum message size (bytes).
    pub max_message_bytes: usize,
    /// Maximum concurrent connections.
    pub max_connections: usize,
    /// Maximum messages per second per connection.
    pub max_messages_per_sec: u32,
}

impl Default for SdkSection {
    fn default() -> Self {
        Self {
            enabled: true,
            socket: PathBuf::from("/run/undenia/sdk.sock"),
            group: "undenia-sdk".into(),
            allowed_uids: Vec::new(),
            max_message_bytes: 256 * 1024,
            max_connections: 64,
            max_messages_per_sec: 500,
        }
    }
}

/// `[metrics]`
#[derive(Clone, Debug, Default, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct MetricsSection {
    /// Address of the Prometheus endpoint. Disabled when absent.
    pub listen: Option<SocketAddr>,
    /// Allow a non-loopback address (exposes a listening port).
    pub allow_remote: bool,
}

/// `[agents]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct AgentsSection {
    /// Use the built-in rules after the user rules.
    pub builtin_rules: bool,
    /// User rules, evaluated first.
    pub rules: Vec<AgentRule>,
    /// Maximum number of tracked agent processes.
    pub max_tracked_processes: usize,
}

impl Default for AgentsSection {
    fn default() -> Self {
        Self {
            builtin_rules: true,
            rules: Vec::new(),
            max_tracked_processes: crate::tracker::DEFAULT_MAX_TRACKED,
        }
    }
}

/// `[capture]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct CaptureSection {
    /// File events under these prefixes are not recorded.
    pub exclude_path_prefixes: Vec<String>,
    /// Record read-only file opens (`file.open`); writes, deletes and renames
    /// are always recorded.
    pub file_reads: bool,
    /// Mask secrets in command lines.
    pub redact_argv: bool,
    /// Paths whose modification by an agent is reported as tampering.
    pub protected_paths: Vec<String>,
}

impl Default for CaptureSection {
    fn default() -> Self {
        Self {
            exclude_path_prefixes: vec![
                "/proc/self/".into(),
                "/proc/thread-self/".into(),
                "/dev/null".into(),
                "/dev/urandom".into(),
                "/dev/random".into(),
                "/dev/tty".into(),
                "/dev/pts/".into(),
            ],
            file_reads: true,
            redact_argv: true,
            protected_paths: vec![
                "/etc/undenia/".into(),
                "/var/lib/undenia/".into(),
                "/usr/bin/undenia-sensor".into(),
                "/etc/systemd/system/undenia-sensor".into(),
                "/usr/lib/systemd/system/undenia-sensor".into(),
                "/lib/systemd/system/undenia-sensor".into(),
            ],
        }
    }
}

fn range<T: PartialOrd + std::fmt::Display + Copy>(name: &str, v: T, lo: T, hi: T) -> Result<()> {
    if v < lo || v > hi {
        return Err(SensorError::Config(format!(
            "{name} must be between {lo} and {hi}, got {v}"
        )));
    }
    Ok(())
}

fn is_loopback_http(endpoint: &str) -> bool {
    let Some(rest) = endpoint.strip_prefix("http://") else {
        return false;
    };
    let host = rest.split('/').next().unwrap_or("");
    let host = host.rsplit_once(':').map_or(host, |(h, _)| h);
    matches!(host, "127.0.0.1" | "[::1]" | "localhost")
}

impl Config {
    /// Parses and validates a configuration.
    pub fn parse(text: &str) -> Result<Self> {
        let c: Config = toml::from_str(text).map_err(|e| SensorError::Config(e.to_string()))?;
        c.validate()?;
        Ok(c)
    }

    /// Reads, parses and validates a configuration file.
    pub fn load(path: &Path) -> Result<Self> {
        if path.extension().is_some_and(|e| e == "yaml" || e == "yml") {
            return Err(SensorError::Config(
                "the sensor reads TOML configuration (see sensor/linux/README.md); YAML is not supported".into(),
            ));
        }
        let meta = std::fs::metadata(path)
            .map_err(|e| SensorError::io(format!("reading {}", path.display()), e))?;
        if meta.len() > MAX_CONFIG_BYTES {
            return Err(SensorError::Config("configuration file too large".into()));
        }
        let text = std::fs::read_to_string(path)
            .map_err(|e| SensorError::io(format!("reading {}", path.display()), e))?;
        Self::parse(&text)
    }

    /// Checks every bound and combination.
    pub fn validate(&self) -> Result<()> {
        if !self.sensor.state_dir.is_absolute() {
            return Err(SensorError::Config(
                "sensor.state_dir must be absolute".into(),
            ));
        }
        if let Some(h) = &self.sensor.host {
            range("length of sensor.host", h.len(), 1, 253)?;
        }
        let b = &self.buffer;
        range("buffer.max_bytes", b.max_bytes, 16 << 20, 64 << 30)?;
        range("buffer.segment_bytes", b.segment_bytes, 64 << 10, 256 << 20)?;
        if b.segment_bytes.saturating_mul(4) > b.max_bytes {
            return Err(SensorError::Config(
                "buffer.segment_bytes must be at most buffer.max_bytes / 4".into(),
            ));
        }
        range("buffer.queue_capacity", b.queue_capacity, 1024, 1 << 22)?;
        range(
            "chain.checkpoint_every_events",
            self.chain.checkpoint_every_events,
            1,
            1000,
        )?;
        range(
            "chain.checkpoint_every_secs",
            self.chain.checkpoint_every_secs,
            1,
            10,
        )?;
        range("health.interval_secs", self.health.interval_secs, 5, 300)?;

        let u = &self.upload;
        range("upload.batch_max_events", u.batch_max_events, 1, 10_000)?;
        range(
            "upload.max_in_flight",
            u.max_in_flight,
            u.batch_max_events as u64,
            1_000_000,
        )?;
        range("upload.backoff_min_ms", u.backoff_min_ms, 50, 60_000)?;
        range(
            "upload.backoff_max_ms",
            u.backoff_max_ms,
            u.backoff_min_ms,
            3_600_000,
        )?;
        range("upload.timeout_secs", u.timeout_secs, 1, 300)?;
        match u.mode {
            UploadMode::Platform => {
                let ep = u.endpoint.as_deref().unwrap_or("");
                if !ep.starts_with("https://") {
                    return Err(SensorError::Config(
                        "platform mode requires an https:// upload.endpoint".into(),
                    ));
                }
                if u.ca_file.is_none() || u.cert_file.is_none() || u.key_file.is_none() {
                    return Err(SensorError::Config(
                        "platform mode requires mutual TLS: upload.ca_file, upload.cert_file and upload.key_file".into(),
                    ));
                }
            }
            UploadMode::Community => {
                let ep = u.endpoint.as_deref().unwrap_or("");
                if !(ep.starts_with("https://") || is_loopback_http(ep)) {
                    return Err(SensorError::Config(
                        "community mode requires https://, or http:// on a loopback address".into(),
                    ));
                }
                if u.cert_file.is_some() != u.key_file.is_some() {
                    return Err(SensorError::Config(
                        "upload.cert_file and upload.key_file go together".into(),
                    ));
                }
            }
            UploadMode::File => {
                let Some(d) = &u.dir else {
                    return Err(SensorError::Config("file mode requires upload.dir".into()));
                };
                if !d.is_absolute() {
                    return Err(SensorError::Config("upload.dir must be absolute".into()));
                }
            }
            UploadMode::None => {}
        }
        if let Some(ep) = &u.endpoint {
            range("length of upload.endpoint", ep.len(), 1, 2048)?;
        }

        let s = &self.sdk;
        if s.enabled {
            if !s.socket.is_absolute() {
                return Err(SensorError::Config("sdk.socket must be absolute".into()));
            }
            range("length of sdk.group", s.group.len(), 1, 64)?;
            range("sdk.max_message_bytes", s.max_message_bytes, 1024, 1 << 20)?;
            range("sdk.max_connections", s.max_connections, 1, 4096)?;
            range(
                "sdk.max_messages_per_sec",
                s.max_messages_per_sec,
                1,
                100_000,
            )?;
            range("number of sdk.allowed_uids", s.allowed_uids.len(), 0, 1024)?;
        }

        if let Some(addr) = self.metrics.listen {
            if !addr.ip().is_loopback() && !self.metrics.allow_remote {
                return Err(SensorError::Config(
                    "metrics.listen must be a loopback address unless metrics.allow_remote = true"
                        .into(),
                ));
            }
        }

        range(
            "agents.max_tracked_processes",
            self.agents.max_tracked_processes,
            16,
            1 << 22,
        )?;
        self.rule_set()?;
        let c = &self.capture;
        range(
            "number of capture.exclude_path_prefixes",
            c.exclude_path_prefixes.len(),
            0,
            1024,
        )?;
        range(
            "number of capture.protected_paths",
            c.protected_paths.len(),
            0,
            1024,
        )?;
        if c.exclude_path_prefixes
            .iter()
            .chain(&c.protected_paths)
            .any(|p| p.is_empty() || p.len() > 4096)
        {
            return Err(SensorError::Config(
                "capture paths must be 1 to 4096 bytes".into(),
            ));
        }
        Ok(())
    }

    /// The agent rule set.
    pub fn rule_set(&self) -> Result<RuleSet> {
        RuleSet::with_builtin(self.agents.rules.clone(), self.agents.builtin_rules)
    }

    /// Journal directory.
    pub fn buffer_dir(&self) -> PathBuf {
        self.buffer
            .dir
            .clone()
            .unwrap_or_else(|| self.sensor.state_dir.join("buffer"))
    }

    /// Journal key file.
    pub fn buffer_key_file(&self) -> PathBuf {
        self.buffer
            .key_file
            .clone()
            .unwrap_or_else(|| self.sensor.state_dir.join("keys").join("buffer.key"))
    }

    /// Signing key file.
    pub fn key_file(&self) -> PathBuf {
        self.sensor
            .key_file
            .clone()
            .unwrap_or_else(|| self.sensor.state_dir.join("keys").join("sensor.key"))
    }

    /// Journal limits.
    pub fn journal_limits(&self) -> JournalLimits {
        JournalLimits {
            max_bytes: self.buffer.max_bytes,
            segment_bytes: self.buffer.segment_bytes,
            reserve_bytes: (self.buffer.max_bytes / 64).max(2 * crate::journal::MAX_RECORD_BYTES),
        }
    }
}

// The core's defaults are Unix paths (`/var/lib/undenia`, the SDK socket):
// on Windows they are not absolute and the Windows sensor replaces them
// (see `sensor/windows/src/config.rs` and its tests).
#[cfg(all(test, unix))]
mod tests {
    use super::*;

    const PLATFORM: &str = r#"
[upload]
mode = "platform"
endpoint = "https://ingest.example.com:443"
ca_file = "/etc/undenia/ca.pem"
cert_file = "/etc/undenia/client.pem"
key_file = "/etc/undenia/client.key"
"#;

    #[test]
    fn defaults_need_upload_settings() {
        assert!(Config::parse("").is_err());
        let c = Config::parse(PLATFORM).unwrap();
        assert_eq!(c.chain.checkpoint_every_events, 1000);
        assert!(c.sdk.enabled);
        assert_eq!(c.buffer_dir(), PathBuf::from("/var/lib/undenia/buffer"));
    }

    #[test]
    fn rejects_unknown_and_out_of_range() {
        assert!(Config::parse(&format!("{PLATFORM}\n[chain]\nfoo = 1\n")).is_err());
        assert!(Config::parse(&format!(
            "{PLATFORM}\n[chain]\ncheckpoint_every_events = 5000\n"
        ))
        .is_err());
        assert!(
            Config::parse(&format!("{PLATFORM}\n[chain]\ncheckpoint_every_secs = 0\n")).is_err()
        );
        assert!(Config::parse(&format!("{PLATFORM}\n[buffer]\nmax_bytes = 1000\n")).is_err());
        assert!(Config::parse(&format!(
            "{PLATFORM}\n[metrics]\nlisten = \"0.0.0.0:9464\"\n"
        ))
        .is_err());
        assert!(Config::parse(&format!(
            "{PLATFORM}\n[metrics]\nlisten = \"0.0.0.0:9464\"\nallow_remote = true\n"
        ))
        .is_ok());
        assert!(Config::parse(&format!(
            "{PLATFORM}\n[metrics]\nlisten = \"127.0.0.1:9464\"\n"
        ))
        .is_ok());
    }

    #[test]
    fn modes() {
        assert!(
            Config::parse("[upload]\nmode = \"platform\"\nendpoint = \"https://x\"\n").is_err()
        );
        assert!(Config::parse(
            "[upload]\nmode = \"community\"\nendpoint = \"http://10.0.0.1:7000\"\n"
        )
        .is_err());
        assert!(Config::parse(
            "[upload]\nmode = \"community\"\nendpoint = \"http://127.0.0.1:7000\"\n"
        )
        .is_ok());
        assert!(
            Config::parse("[upload]\nmode = \"community\"\nendpoint = \"https://srv:7000\"\n")
                .is_ok()
        );
        assert!(Config::parse("[upload]\nmode = \"file\"\n").is_err());
        assert!(Config::parse("[upload]\nmode = \"file\"\ndir = \"/var/log/undenia\"\n").is_ok());
        assert!(Config::parse("[upload]\nmode = \"none\"\n").is_ok());
    }

    #[test]
    fn user_rules() {
        let c = Config::parse(
            r#"
[upload]
mode = "none"
[agents]
builtin_rules = false
[[agents.rules]]
id = "my-agent"
name = "My agent"
exe_paths = ["/opt/agents/*"]
"#,
        )
        .unwrap();
        assert_eq!(c.rule_set().unwrap().len(), 1);
        assert!(
            Config::parse("[upload]\nmode = \"none\"\n[[agents.rules]]\nid = \"x\"\n").is_err()
        );
    }
}
