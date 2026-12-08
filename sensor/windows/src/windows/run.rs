// SPDX-License-Identifier: Apache-2.0

//! Start and stop of the Windows sensor, shared by the service and the
//! console mode.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use ed25519_dalek::SigningKey;
use tokio::sync::watch;
use undenia_sensor_core::journal::JournalKey;
use undenia_sensor_core::keys::{CheckpointSigner, FileSigner};
use undenia_sensor_core::runtime::{self, Secrets, StartArgs};

use super::acl;
use super::driver::{self, DriverPort};
use super::etw::EtwSession;
use super::eventlog::{self, EventLog};
use super::keyprov::Protectors;
use super::pipe::{self, PipeSettings};
use super::procinfo::{self, SystemQuery};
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
    let transport = runtime::build_transport(&cfg.core, sensor)?;
    let listeners = runtime::bind_listeners(&cfg.core)?;
    let running = runtime::start(StartArgs {
        config: cfg.core.clone(),
        sensor,
        secrets,
        transport,
        listeners,
        os: os_description(),
        uploader: None,
        pipeline: None,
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

    // Tamper protection.
    let mut port = None;
    if cfg.windows.driver {
        match DriverPort::connect() {
            Ok(Some(mut p)) => {
                let paths = driver::device_paths(&devices, &cfg.core.capture.protected_paths);
                if let Err(e) = driver::persist_paths(&paths) {
                    tracing::warn!(error = %e, "could not persist protected paths");
                }
                p.send(&crate::driver_proto::Command::SetProtectedPaths(paths))?;
                p.start_reader(sender.clone(), devices.clone(), pid)?;
                port = Some(p);
            }
            Ok(None) | Err(_) if !cfg.windows.driver_required => {
                if let Some(l) = &log {
                    l.warning(eventlog::ID_DEGRADED, "The undenia-filter driver is not running: files and process of the sensor are protected by ACLs only.");
                }
            }
            Ok(None) => {
                etw.stop();
                let _ = running.stop("driver_missing").await;
                return Err(WinError::Driver("driver required but not running".into()));
            }
            Err(e) => {
                etw.stop();
                let _ = running.stop("driver_failed").await;
                return Err(e);
            }
        }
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

    if let Some(l) = &log {
        l.info(
            eventlog::ID_STARTED,
            &format!("Undenia sensor {sensor} started (public key {public_key})."),
        );
    }
    on_running();

    let mut tick = tokio::time::interval(Duration::from_secs(60));
    let reason = loop {
        tokio::select! {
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
