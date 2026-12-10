// SPDX-License-Identifier: Apache-2.0

//! Wiring of the sensor's parts, in the order a privileged platform layer
//! needs:
//!
//! 1. [`load_identity`] and [`load_secrets`] read the sensor id and keys
//!    (root-only files), [`build_transport`] reads the TLS client key, and
//!    [`bind_listeners`] opens the SDK socket and the optional metrics port.
//! 2. The platform layer loads its capture programs and drops privileges.
//! 3. [`start`] opens the journal (as the unprivileged user), starts the
//!    pipeline thread and the uploader, SDK and metrics tasks.
//! 4. [`Running::stop`] records the stop, signs the final checkpoint and
//!    drains the uploader.

use std::path::Path;
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;

use tokio::sync::watch;
use undenia_format::Uuid7;

use crate::config::{Config, UploadMode};
use crate::error::{Result, SensorError};
use crate::journal::{Journal, JournalKey};
use crate::keys::{CheckpointSigner, FileSigner};
use crate::pipeline::{CaptureSender, Pipeline, PipelineConfig};
use crate::stats::Stats;
use crate::tracker::ProcessTracker;
use crate::transport::file::FileTransport;
use crate::transport::grpc::{GrpcSettings, GrpcTransport, TlsFiles};
use crate::transport::{BoxFuture, Session, Transport};
use crate::uploader::{Uploader, UploaderConfig};
use crate::{ids, secure_file};

/// Name of the sensor id file in the state directory and in the buffer.
pub const SENSOR_ID_FILE: &str = "sensor.id";
/// Name of the key in `$CREDENTIALS_DIRECTORY` (systemd `LoadCredential=`).
pub const CREDENTIAL_NAME: &str = "sensor.key";

/// Reads the sensor id, creating it if `create` is set.
pub fn load_identity(cfg: &Config, create: bool) -> Result<Uuid7> {
    let p = cfg.sensor.state_dir.join(SENSOR_ID_FILE);
    match std::fs::read_to_string(&p) {
        Ok(s) => Ok(Uuid7::parse(s.trim(), "sensor.id")?),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound && create => {
            // The state directory may be readable (the sensor id is public);
            // the keys and buffer directories below it are private.
            std::fs::create_dir_all(&cfg.sensor.state_dir).map_err(|e| {
                SensorError::io(format!("creating {}", cfg.sensor.state_dir.display()), e)
            })?;
            let id = ids::new_uuid7()?;
            secure_file::write_atomic(&p, format!("{id}\n").as_bytes(), 0o644)?;
            Ok(id)
        }
        Err(e) => Err(SensorError::io(format!("reading {}", p.display()), e)),
    }
}

/// Secrets loaded before privileges are dropped.
pub struct Secrets {
    /// Checkpoint signer.
    pub signer: Arc<dyn CheckpointSigner>,
    /// Journal encryption key.
    pub journal_key: JournalKey,
}

impl std::fmt::Debug for Secrets {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Secrets")
            .field("public_key", &self.signer.public_key().to_b64())
            .finish_non_exhaustive()
    }
}

/// Loads (or with `create`, creates) the signing and buffer keys.
pub fn load_secrets(cfg: &Config, create: bool) -> Result<Secrets> {
    let signer: FileSigner = match std::env::var_os("CREDENTIALS_DIRECTORY") {
        Some(dir) if Path::new(&dir).join(CREDENTIAL_NAME).exists() => {
            FileSigner::load(&Path::new(&dir).join(CREDENTIAL_NAME))?
        }
        _ => {
            let key_file = cfg.key_file();
            if create {
                if let Some(d) = key_file.parent() {
                    secure_file::ensure_private_dir(d)?;
                }
                FileSigner::load_or_create(&key_file)?.0
            } else {
                FileSigner::load(&key_file)?
            }
        }
    };
    let bk = cfg.buffer_key_file();
    if create {
        if let Some(d) = bk.parent() {
            secure_file::ensure_private_dir(d)?;
        }
    }
    let journal_key = if create {
        JournalKey::load_or_create(&bk)?
    } else {
        JournalKey::load(&bk)?
    };
    Ok(Secrets {
        signer: Arc::new(signer),
        journal_key,
    })
}

/// Any of the built-in transports.
#[derive(Debug, Clone)]
pub enum AnyTransport {
    /// gRPC (platform or community).
    Grpc(Box<GrpcTransport>),
    /// JSON Lines files.
    File(FileTransport),
}

impl Transport for AnyTransport {
    fn connect(&self) -> BoxFuture<'_, Result<Session>> {
        match self {
            AnyTransport::Grpc(t) => t.connect(),
            AnyTransport::File(t) => t.connect(),
        }
    }

    fn describe(&self) -> String {
        match self {
            AnyTransport::Grpc(t) => t.describe(),
            AnyTransport::File(t) => t.describe(),
        }
    }
}

/// Builds the configured transport (reads the TLS client key).
pub fn build_transport(cfg: &Config, sensor: Uuid7) -> Result<Option<AnyTransport>> {
    let u = &cfg.upload;
    let grpc = |require_mtls: bool| -> Result<AnyTransport> {
        Ok(AnyTransport::Grpc(Box::new(GrpcTransport::new(
            &GrpcSettings {
                endpoint: u.endpoint.clone().unwrap_or_default(),
                tls: TlsFiles {
                    ca_file: u.ca_file.clone(),
                    cert_file: u.cert_file.clone(),
                    key_file: u.key_file.clone(),
                    server_name: u.server_name.clone(),
                },
                require_mtls,
                timeout: Duration::from_secs(u.timeout_secs),
            },
        )?)))
    };
    Ok(match u.mode {
        UploadMode::Platform => Some(grpc(true)?),
        UploadMode::Community => Some(grpc(false)?),
        UploadMode::File => {
            let dir = u
                .dir
                .clone()
                .ok_or_else(|| SensorError::Config("upload.dir".into()))?;
            Some(AnyTransport::File(FileTransport::new(dir, sensor)?))
        }
        UploadMode::None => None,
    })
}

/// Sockets opened before privileges are dropped.
#[derive(Debug, Default)]
pub struct Listeners {
    /// SDK socket.
    #[cfg(unix)]
    pub sdk: Option<(std::os::unix::net::UnixListener, crate::sdk::SdkSettings)>,
    /// Metrics endpoint.
    pub metrics: Option<std::net::TcpListener>,
}

/// Binds the SDK socket and the metrics endpoint as configured.
pub fn bind_listeners(cfg: &Config) -> Result<Listeners> {
    let mut l = Listeners::default();
    #[cfg(unix)]
    if cfg.sdk.enabled {
        let gid = crate::sdk::resolve_group(&cfg.sdk.group);
        if gid.is_none() {
            tracing::warn!(group = %cfg.sdk.group, "SDK group not found: socket restricted to the sensor user");
        }
        let s = crate::sdk::SdkSettings {
            path: cfg.sdk.socket.clone(),
            gid,
            allowed_uids: cfg.sdk.allowed_uids.clone(),
            max_message_bytes: cfg.sdk.max_message_bytes,
            max_connections: cfg.sdk.max_connections,
            max_messages_per_sec: cfg.sdk.max_messages_per_sec,
            idle_timeout: Duration::from_secs(300),
        };
        l.sdk = Some((crate::sdk::bind(&s)?, s));
    }
    if let Some(addr) = cfg.metrics.listen {
        l.metrics = Some(crate::metrics::bind(addr)?);
    }
    Ok(l)
}

/// Host name of the machine.
pub fn hostname() -> String {
    #[cfg(unix)]
    {
        let u = rustix::system::uname();
        u.nodename().to_string_lossy().into_owned()
    }
    #[cfg(not(unix))]
    {
        std::env::var("COMPUTERNAME").unwrap_or_default()
    }
}

/// Pipeline settings derived from the configuration.
pub fn pipeline_config(cfg: &Config, os: String) -> PipelineConfig {
    PipelineConfig {
        checkpoint_every_events: cfg.chain.checkpoint_every_events,
        checkpoint_every: Duration::from_secs(cfg.chain.checkpoint_every_secs),
        health_every: Duration::from_secs(cfg.health.interval_secs),
        tick: Duration::from_millis(100),
        version: env!("CARGO_PKG_VERSION").into(),
        host: cfg.sensor.host.clone().unwrap_or_else(hostname),
        os,
        exclude_path_prefixes: cfg.capture.exclude_path_prefixes.clone(),
        file_reads: cfg.capture.file_reads,
        redact_argv: cfg.capture.redact_argv,
        protected_paths: cfg.capture.protected_paths.clone(),
        sensor_pid: std::process::id(),
        usage: crate::health::sample,
        capture_mode: None,
        best_effort_modes: Vec::new(),
    }
}

/// Checks that the buffer belongs to this sensor id (or claims it).
fn bind_buffer_to_sensor(dir: &Path, sensor: Uuid7) -> Result<()> {
    secure_file::ensure_private_dir(dir)?;
    let p = dir.join(SENSOR_ID_FILE);
    match std::fs::read_to_string(&p) {
        Ok(s) if s.trim() == sensor.to_string() => Ok(()),
        Ok(_) => Err(SensorError::Journal(
            "the buffer belongs to another sensor id: refusing to mix chains".into(),
        )),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            secure_file::write_atomic(&p, format!("{sensor}\n").as_bytes(), 0o600)
        }
        Err(e) => Err(SensorError::io("reading buffer sensor id", e)),
    }
}

/// A running sensor.
pub struct Running {
    sender: CaptureSender,
    shutdown: watch::Sender<bool>,
    pipeline: Option<JoinHandle<Result<()>>>,
    tasks: Vec<tokio::task::JoinHandle<Result<()>>>,
    /// Shared counters.
    pub stats: Arc<Stats>,
    /// The sensor id.
    pub sensor: Uuid7,
    /// The journal (for diagnostics and tests).
    pub journal: Arc<Mutex<Journal>>,
}

impl std::fmt::Debug for Running {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Running")
            .field("sensor", &self.sensor)
            .finish_non_exhaustive()
    }
}

impl Running {
    /// The queue into which capture layers push observations.
    pub fn sender(&self) -> CaptureSender {
        self.sender.clone()
    }

    /// Whether the pipeline thread has ended (an error stops the sensor).
    pub fn pipeline_finished(&self) -> bool {
        self.pipeline.as_ref().is_none_or(|h| h.is_finished())
    }

    /// Stops the sensor: records `sensor.stopped`, signs the final
    /// checkpoint, then drains the uploader.
    pub async fn stop(mut self, reason: &str) -> Result<()> {
        self.sender.shutdown(reason);
        let mut result = Ok(());
        if let Some(h) = self.pipeline.take() {
            result = tokio::task::spawn_blocking(move || h.join())
                .await
                .map_err(|e| SensorError::Journal(e.to_string()))?
                .map_err(|_| SensorError::Journal("pipeline thread panicked".into()))?;
        }
        let _ = self.shutdown.send(true);
        for t in self.tasks.drain(..) {
            match tokio::time::timeout(Duration::from_secs(10), t).await {
                Ok(Ok(Err(e))) => tracing::warn!(error = %e, "task ended with an error"),
                Ok(Err(e)) => tracing::warn!(error = %e, "task panicked"),
                Err(_) => tracing::warn!("task did not stop in time"),
                Ok(Ok(Ok(()))) => {}
            }
        }
        result
    }
}

/// Everything [`start`] needs.
#[derive(Debug)]
pub struct StartArgs {
    /// Validated configuration.
    pub config: Config,
    /// Sensor id.
    pub sensor: Uuid7,
    /// Keys.
    pub secrets: Secrets,
    /// Upload transport (`None`: keep local).
    pub transport: Option<AnyTransport>,
    /// Bound sockets.
    pub listeners: Listeners,
    /// Operating system description for `sensor.started`.
    pub os: String,
    /// Upload settings override (tests).
    pub uploader: Option<UploaderConfig>,
    /// Pipeline settings override (tests).
    pub pipeline: Option<PipelineConfig>,
    /// Capture mode at start, for platforms that report one (Windows:
    /// `"etw"` or `"etw+minifilter"`); overrides the pipeline settings.
    pub capture_mode: Option<String>,
}

/// Opens the journal and starts every task on the current Tokio runtime.
pub fn start(args: StartArgs) -> Result<Running> {
    let StartArgs {
        config,
        sensor,
        secrets,
        transport,
        listeners,
        os,
        uploader,
        pipeline,
        capture_mode,
    } = args;
    let dir = config.buffer_dir();
    bind_buffer_to_sensor(&dir, sensor)?;
    let (journal, recovery) = Journal::open(&dir, &secrets.journal_key, config.journal_limits())?;
    if recovery.damaged_segments > 0 || !recovery.holes.is_empty() {
        tracing::warn!(
            truncated = recovery.truncated_bytes,
            holes = recovery.holes.len(),
            "local buffer repaired after an unclean stop"
        );
    }
    let journal = Arc::new(Mutex::new(journal));
    let stats = Arc::new(Stats::new());
    if let Some(a) = recovery.acked {
        Stats::set(&stats.acked_seq, a);
    }
    let (sender, rx, lost) = CaptureSender::channel(config.buffer.queue_capacity);
    let tracker = ProcessTracker::new(
        config.rule_set()?,
        config.agents.max_tracked_processes,
        ids::session_id,
    );
    let mut pcfg = pipeline.unwrap_or_else(|| pipeline_config(&config, os));
    if capture_mode.is_some() {
        pcfg.capture_mode = capture_mode;
    }
    let p = Pipeline::start(
        pcfg,
        sensor,
        journal.clone(),
        &recovery,
        secrets.signer.clone(),
        tracker,
        stats.clone(),
        lost,
        ids::now(),
        0,
    )?;
    let handle = std::thread::Builder::new()
        .name("undenia-pipeline".into())
        .spawn(move || {
            let r = p.run(rx);
            if let Err(e) = &r {
                tracing::error!(error = %e, "pipeline stopped");
            }
            r
        })
        .map_err(|e| SensorError::io("spawning pipeline thread", e))?;

    let (shutdown, shutdown_rx) = watch::channel(false);
    let mut tasks = Vec::new();
    if let Some(t) = transport {
        let u = &config.upload;
        let ucfg = uploader.unwrap_or(UploaderConfig {
            batch_max_events: u.batch_max_events,
            max_in_flight: u.max_in_flight,
            backoff_min: Duration::from_millis(u.backoff_min_ms),
            backoff_max: Duration::from_millis(u.backoff_max_ms),
            timeout: Duration::from_secs(u.timeout_secs),
            drain_timeout: Duration::from_secs(5),
        });
        let up = Uploader::new(t, journal.clone(), sensor, stats.clone(), ucfg);
        tasks.push(tokio::spawn(up.run(shutdown_rx.clone())));
    }
    #[cfg(unix)]
    if let Some((l, s)) = listeners.sdk {
        tasks.push(tokio::spawn(crate::sdk::serve(
            l,
            s,
            sender.clone(),
            stats.clone(),
            shutdown_rx.clone(),
        )));
    }
    {
        // Status file for `undenia-sensor health` (probes without a port).
        let path = dir.join(crate::health::STATUS_FILE);
        let stats = stats.clone();
        let mut stop = shutdown_rx.clone();
        tasks.push(tokio::spawn(async move {
            let mut every = tokio::time::interval(Duration::from_secs(2));
            loop {
                tokio::select! {
                    _ = every.tick() => {
                        let text = stats.status_json(ids::unix_ms());
                        let p = path.clone();
                        let r = tokio::task::spawn_blocking(move || secure_file::write_atomic(&p, text.as_bytes(), 0o600)).await;
                        if let Ok(Err(e)) = r {
                            tracing::warn!(error = %e, "status file not written");
                        }
                    }
                    _ = stop.changed() => {
                        let _ = std::fs::remove_file(&path);
                        return Ok(());
                    }
                }
            }
        }));
    }
    if let Some(l) = listeners.metrics {
        tasks.push(tokio::spawn(crate::metrics::serve(
            l,
            stats.clone(),
            shutdown_rx.clone(),
        )));
    }
    Ok(Running {
        sender,
        shutdown,
        pipeline: Some(handle),
        tasks,
        stats,
        sensor,
        journal,
    })
}
