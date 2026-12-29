// SPDX-License-Identifier: Apache-2.0

//! Start and stop of the Windows sensor, shared by the service and the
//! console mode.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant};

use ed25519_dalek::SigningKey;
use tokio::sync::{mpsc, watch};
use undenia_sensor_core::journal::JournalKey;
use undenia_sensor_core::keys::{CheckpointSigner, FileSigner};
use undenia_sensor_core::runtime::{self, Secrets, StartArgs};

use super::acl;
use super::control::{self, ControlContext};
use super::driver::{self, DriverPort, PortProbe};
use super::etw::EtwSession;
use super::eventlog::{self, EventLog};
use super::keyprov::Protectors;
use super::pipe::{self, PipeSettings};
use super::procinfo::{self, SystemQuery};
use crate::capture_mode::{
    self, CaptureMode, DriverPolicy, DriverSupervisor, ModeChange, Retry, Startup,
};
use crate::config::{self, Folders, WinConfig};
use crate::decode::{Decoder, DecoderConfig};
use crate::error::{Result, WinError};
use crate::keystore::{self, Purpose};
use crate::security;

/// Why the sensor stops.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StopReason {
    /// `SERVICE_CONTROL_STOP` from the Service Control Manager (an
    /// administrator, or the installer during an upgrade).
    ServiceStop,
    /// System shutdown.
    Shutdown,
    /// Ctrl+C in console mode.
    Console,
}

impl StopReason {
    /// Text recorded in `sensor.stopped` and in the event log.
    pub fn as_str(&self) -> &'static str {
        match self {
            StopReason::ServiceStop => "service_stop",
            StopReason::Shutdown => "system_shutdown",
            StopReason::Console => "console_interrupt",
        }
    }
}

/// Loads the configuration from `path` (default location if `None`).
pub fn load_config(path: Option<&Path>) -> Result<(WinConfig, Folders, PathBuf)> {
    let folders = Folders::from_env();
    let p = path
        .map(Path::to_path_buf)
        .unwrap_or_else(|| folders.config_file());
    acl::check_only(&p, &["SY", "BA"])?;
    let cfg = config::load(&p, &folders)?;
    Ok((cfg, folders, p))
}

/// Applies `sddl` to a directory under the sensor's data folder, or checks a
/// directory configured elsewhere (it is never modified: applying a
/// SYSTEM-only DACL to, say, `C:\` would break the machine).
fn secure_dir(path: &Path, sddl: &str, data_dir: &Path, allowed: &[&str]) -> Result<()> {
    if path.starts_with(data_dir) {
        acl::ensure_dir(path, sddl)
    } else {
        acl::check_only(path, allowed)
    }
}

fn load_secret(
    path: &Path,
    purpose: Purpose,
    prot: &Protectors,
    data_dir: &Path,
) -> Result<zeroize::Zeroizing<[u8; 32]>> {
    if let Some(d) = path.parent() {
        secure_dir(d, security::SDDL_PRIVATE, data_dir, &["SY"])?;
    }
    if path.exists() {
        acl::check_only(path, &["SY"])?;
    }
    let (secret, created) = keystore::load_or_create(
        path,
        purpose,
        &prot.all(),
        Some(prot.creator()),
        acl::create_private_file,
    )?;
    if created {
        tracing::info!(path = %path.display(), method = ?prot.create, "created protected key");
    }
    Ok(secret)
}

/// Loads (or creates) the signing and buffer keys.
pub fn load_secrets(cfg: &WinConfig, folders: &Folders) -> Result<Secrets> {
    let prot = Protectors::select(cfg.windows.key_protection)?;
    let data = folders.data_dir();
    let seed = load_secret(&cfg.core.key_file(), Purpose::Signing, &prot, &data)?;
    let jk = load_secret(&cfg.core.buffer_key_file(), Purpose::Journal, &prot, &data)?;
    let signer: Arc<dyn CheckpointSigner> =
        Arc::new(FileSigner::from_key(SigningKey::from_bytes(&seed)));
    Ok(Secrets {
        signer,
        journal_key: JournalKey::from_bytes(*jk),
    })
}

fn prepare_dirs(cfg: &WinConfig, folders: &Folders) -> Result<()> {
    let data = folders.data_dir();
    acl::ensure_dir(&data, security::SDDL_CONFIG_DIR)?;
    secure_dir(
        &cfg.core.sensor.state_dir,
        security::SDDL_STATE_DIR,
        &data,
        &["SY", "BA"],
    )?;
    secure_dir(
        &cfg.core.buffer_dir(),
        security::SDDL_PRIVATE,
        &data,
        &["SY"],
    )?;
    if let Some(d) = &cfg.core.upload.dir {
        secure_dir(d, security::SDDL_EXPORT_DIR, &data, &["SY", "BA"])?;
    }
    for f in [&cfg.core.upload.key_file, &cfg.core.upload.cert_file]
        .into_iter()
        .flatten()
    {
        acl::check_only(f, &["SY", "BA"])?;
    }
    Ok(())
}

fn os_description() -> String {
    format!("windows {}", std::env::consts::ARCH)
}

/// Sends the protected paths to a connected driver and starts its reader.
fn resume_driver(
    p: &mut DriverPort,
    cfg: &WinConfig,
    devices: &crate::paths::DeviceMap,
    sender: &undenia_sensor_core::pipeline::CaptureSender,
    pid: u32,
    lost: &mpsc::UnboundedSender<()>,
) -> Result<()> {
    let paths = driver::device_paths(devices, &cfg.core.capture.protected_paths);
    if let Err(e) = driver::persist_paths(&paths) {
        tracing::warn!(error = %e, "could not persist protected paths");
    }
    p.send(&crate::driver_proto::Command::SetProtectedPaths(paths))?;
    p.start_reader(sender.clone(), devices.clone(), pid, lost.clone())
}

/// Records a change of capture mode in the chain and the event log.
fn record_change(
    change: ModeChange,
    sender: &undenia_sensor_core::pipeline::CaptureSender,
    log: Option<&EventLog>,
) {
    tracing::info!(from = %change.from, to = %change.to, reason = change.reason, "capture mode changed");
    if !sender.capture_mode_changed(change.to.as_str(), change.reason) {
        tracing::warn!("capture mode change not recorded: pipeline stopped");
    }
    if let Some(l) = log {
        if change.to == CaptureMode::Etw {
            l.warning(
                eventlog::ID_DEGRADED,
                &format!(
                    "The undenia-filter driver disconnected: capture continues with ETW only (capture mode etw). At most one reconnection attempt is made in {} s.",
                    capture_mode::RECONNECT_DELAY.as_secs()
                ),
            );
        } else {
            l.info(
                eventlog::ID_CAPTURE_MODE,
                "The undenia-filter driver is connected again (capture mode etw+minifilter).",
            );
        }
    }
}

/// Runs the sensor until `stop` carries a reason. `on_running` is called
/// once capture has started.
pub async fn run(
    config_path: Option<&Path>,
    mut stop: watch::Receiver<Option<StopReason>>,
    on_running: impl FnOnce(),
) -> Result<()> {
    let log = EventLog::open().ok();
    // Enforce the configuration folder's DACL before reading from it.
    acl::ensure_dir(&Folders::from_env().data_dir(), security::SDDL_CONFIG_DIR)?;
    let (cfg, folders, path) = load_config(config_path)?;
    tracing::info!(config = %path.display(), "configuration loaded");
    prepare_dirs(&cfg, &folders)?;
    let sensor = runtime::load_identity(&cfg.core, true)?;
    let secrets = load_secrets(&cfg, &folders)?;
    let public_key = secrets.signer.public_key().to_b64();
    let control_ctx = ControlContext {
        sensor,
        signer: secrets.signer.clone(),
        host: cfg
            .core
            .sensor
            .host
            .clone()
            .unwrap_or_else(runtime::hostname),
        tls_dir: cfg.core.sensor.state_dir.join("tls"),
    };
    let transport = runtime::build_transport(&cfg.core, sensor)?;
    let listeners = runtime::bind_listeners(&cfg.core)?;

    // Optional minifilter: a single connection attempt, before the chain
    // starts so that `sensor.started` carries the actual capture mode.
    let startup = capture_mode::probe_at_start(
        DriverPolicy {
            enabled: cfg.windows.driver,
            required: cfg.windows.driver_required,
        },
        &mut PortProbe,
    )
    .map_err(|e| WinError::Driver(e.to_string()))?;
    let mode = startup.mode();
    let mut port = None;
    match startup {
        Startup::WithDriver(p) => port = Some(p),
        Startup::EtwOnly(reason) => {
            tracing::info!(
                reason = reason.code(),
                "capture mode etw (minifilter not used)"
            );
            if let capture_mode::EtwOnlyReason::ConnectFailed(e) = &reason {
                tracing::warn!(error = %e, "the undenia-filter driver is loaded but the connection failed");
            }
        }
    }

    let running = runtime::start(StartArgs {
        config: cfg.core.clone(),
        sensor,
        secrets,
        transport,
        listeners,
        os: os_description(),
        uploader: None,
        pipeline: None,
        capture_mode: Some(mode.as_str().to_owned()),
    })?;
    let pid = std::process::id();
    let sender = running.sender();

    // Capture.
    let devices = procinfo::device_map();
    let decoder = Decoder::new(
        cfg.core.rule_set()?,
        devices.clone(),
        SystemQuery {
            enabled: cfg.windows.process_details,
        },
        DecoderConfig {
            max_open_files: cfg.windows.max_open_files,
            max_tracked_processes: cfg.core.agents.max_tracked_processes,
            udp_window_secs: cfg.windows.udp_window_secs,
            file_reads: cfg.core.capture.file_reads,
        },
        pid,
    );
    let etw = match EtwSession::start(
        &cfg.windows.etw_session,
        cfg.windows.etw_buffer_kib,
        decoder,
        sender.clone(),
    ) {
        Ok(e) => e,
        Err(e) => {
            let _ = running.stop("etw_failed").await;
            return Err(e);
        }
    };

    // Agents started before the sensor (ETW is already running, so nothing
    // started after the scan is missed).
    etw.seed(&procinfo::snapshot(), &sender);

    // Optional tamper protection (minifilter). Without it, files and
    // process of the sensor are protected by ACLs and the service DACL.
    let base = Instant::now();
    let mono_ms = move || base.elapsed().as_millis() as u64;
    let (lost_tx, mut lost_rx) = mpsc::unbounded_channel::<()>();
    let mut supervisor = DriverSupervisor::new(mode);
    if let Some(mut p) = port.take() {
        match resume_driver(&mut p, &cfg, &devices, &sender, pid, &lost_tx) {
            Ok(()) => port = Some(p),
            Err(e) if !cfg.windows.driver_required => {
                tracing::warn!(error = %e, "could not configure the undenia-filter driver");
                p.close(false);
                if let Some(c) = supervisor.on_resume_failed() {
                    record_change(c, &sender, log.as_ref());
                }
            }
            Err(e) => {
                p.close(false);
                etw.stop();
                let _ = running.stop("driver_failed").await;
                return Err(e);
            }
        }
    }
    if let Some(l) = &log {
        l.info(
            eventlog::ID_CAPTURE_MODE,
            &format!(
                "Capture mode {}{}",
                supervisor.mode(),
                if supervisor.mode() == CaptureMode::Etw {
                    ": the undenia-filter driver is not used; files and process of the sensor are protected by ACLs and the service DACL."
                } else {
                    "."
                }
            ),
        );
    }

    // SDK pipe.
    let (pipe_stop, pipe_stop_rx) = watch::channel(false);
    let mut pipe_task = None;
    if cfg.sdk_enabled {
        let settings = PipeSettings {
            name: cfg.windows.pipe_name.clone(),
            sddl: security::pipe_sddl(&cfg.windows.pipe_allowed_sids),
            max_message_bytes: cfg.core.sdk.max_message_bytes,
            max_connections: cfg.core.sdk.max_connections,
            max_messages_per_sec: cfg.core.sdk.max_messages_per_sec,
            idle_timeout: Duration::from_secs(300),
        };
        match pipe::bind(settings) {
            Ok(b) => {
                pipe_task = Some(tokio::spawn(pipe::serve(
                    b,
                    sender.clone(),
                    running.stats.clone(),
                    pipe_stop_rx,
                )));
            }
            Err(e) => {
                if let Some(p) = port.take() {
                    p.close(false);
                }
                etw.stop();
                let _ = running.stop("sdk_pipe_failed").await;
                return Err(e);
            }
        }
    }

    // Administration pipe. Capture does not depend on it: a name already
    // taken is reported, and the commands refuse to talk to another process.
    let mut control_task = None;
    match control::bind() {
        Ok(b) => {
            control_task = Some(tokio::spawn(control::serve(
                b,
                control_ctx,
                pipe_stop.subscribe(),
            )));
        }
        Err(e) => {
            tracing::warn!(error = %e, "control pipe not available: enroll and pubkey will not work");
        }
    }

    if let Some(l) = &log {
        l.info(
            eventlog::ID_STARTED,
            &format!("Undenia sensor {sensor} started (public key {public_key})."),
        );
    }
    on_running();

    let mut tick = tokio::time::interval(Duration::from_secs(60));
    let reason = loop {
        let retry_in = supervisor
            .retry_at_ms()
            .map(|t| Duration::from_millis(t.saturating_sub(mono_ms())));
        tokio::select! {
            Some(()) = lost_rx.recv() => {
                if let Some(p) = port.take() {
                    p.close(false);
                }
                if let Some(c) = supervisor.on_driver_lost(mono_ms()) {
                    record_change(c, &sender, log.as_ref());
                }
            }
            _ = tokio::time::sleep(retry_in.unwrap_or(Duration::MAX)), if retry_in.is_some() => {
                match supervisor.poll(&mut PortProbe, mono_ms()) {
                    Retry::Reconnected(mut p, change) => {
                        match resume_driver(&mut p, &cfg, &devices, &sender, pid, &lost_tx) {
                            Ok(()) => {
                                port = Some(p);
                                record_change(change, &sender, log.as_ref());
                            }
                            Err(e) => {
                                tracing::warn!(error = %e, "could not configure the reconnected driver");
                                p.close(false);
                                // Mode stays etw: nothing new to record.
                                let _ = supervisor.on_resume_failed();
                            }
                        }
                    }
                    Retry::GaveUp(e) => {
                        tracing::info!(error = %e, "driver reconnection failed: capture mode etw until restart");
                        if let Some(l) = &log {
                            l.info(eventlog::ID_CAPTURE_MODE, "The undenia-filter driver did not come back: capture continues with ETW only until the service restarts.");
                        }
                    }
                    Retry::NotDue => {}
                }
            }
            r = stop.changed() => {
                match (r, stop.borrow().clone()) {
                    (_, Some(reason)) => break reason.as_str().to_owned(),
                    (Err(_), None) => break "controller_gone".to_owned(),
                    (Ok(()), None) => {}
                }
            }
            _ = tick.tick() => {
                etw.refresh_devices(procinfo::device_map());
                if running.pipeline_finished() {
                    break "pipeline_failed".to_owned();
                }
            }
        }
    };

    tracing::info!(reason = %reason, "stopping");
    if let Some(l) = &log {
        l.info(
            eventlog::ID_STOPPING,
            &format!("Undenia sensor stopping: {reason}."),
        );
    }
    etw.stop();
    let _ = pipe_stop.send(true);
    if let Some(t) = pipe_task {
        let _ = tokio::time::timeout(Duration::from_secs(5), t).await;
    }
    if let Some(t) = control_task {
        let _ = tokio::time::timeout(Duration::from_secs(5), t).await;
    }
    if let Some(p) = port {
        // Only an explicit stop through the SCM (administrators, installer)
        // suspends file protection; a shutdown or a crash leaves it on.
        p.close(reason == StopReason::ServiceStop.as_str());
    }
    let r = running.stop(&reason).await.map_err(WinError::from);
    if let Some(l) = &log {
        match &r {
            Ok(()) => l.info(
                eventlog::ID_STOPPED,
                &format!("Undenia sensor stopped: {reason}."),
            ),
            Err(e) => l.error(
                eventlog::ID_ERROR,
                &format!("Undenia sensor stopped with an error: {e}."),
            ),
        }
    }
    if reason == "pipeline_failed" {
        return Err(WinError::Service("the pipeline stopped".into()));
    }
    r
}
