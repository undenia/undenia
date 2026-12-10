// SPDX-License-Identifier: Apache-2.0

//! The user-space sensor daemon (`undenia-sensor run`), independent of the
//! operating system interfaces so that it is tested everywhere: the macOS
//! sources are passed in by `main.rs`, tests pass simulated ones.
//!
//! 1. Decide the capture mode once ([`crate::capture_mode::probe_at_start`]).
//!    When the Endpoint Security extension captures, return
//!    [`Outcome::Deferred`] without touching the state folder: the caller
//!    exits successfully and launchd does not restart it.
//! 2. Take the capture lock ([`crate::capture_lock`]); if the extension took
//!    it in the meantime, defer as well.
//! 3. Start the core with `capture_mode = "userspace"`; the pipeline marks
//!    every captured event `"completeness": "best_effort"`.
//! 4. Run the capture loop ([`crate::userspace::run`]) on its own thread
//!    until `stop` is set, then stop the core (`sensor.stopped`, final
//!    checkpoint, upload drain).

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use undenia_sensor_core::config::Config;
use undenia_sensor_core::health::Usage;
use undenia_sensor_core::runtime::{self, StartArgs};

use crate::capture_lock::{lock_path, CaptureLock};
use crate::capture_mode::{probe_at_start, CaptureMode, EndpointSecurityProbe, Startup};
use crate::config::MacSettings;
use crate::error::{MacError, Result};
use crate::userspace::{self, FsTrigger, LoopSettings, ProcWatcher, ProcessSource, ScanLimits};

/// How a run ended.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Outcome {
    /// The Endpoint Security extension captures: nothing was done.
    Deferred(&'static str),
    /// The user-space sensor ran and stopped for this reason.
    Stopped(String),
}

/// Loads the configuration and the `[platform]` settings.
pub fn load(path: &Path) -> Result<(Config, MacSettings)> {
    let cfg = crate::config::load(path)?;
    let mac = MacSettings::from_table(&cfg.platform)?;
    Ok((cfg, mac))
}

/// Decides the capture mode, sleeping for real during the grace period.
pub fn decide<P: EndpointSecurityProbe>(probe: &mut P, mac: &MacSettings) -> Startup {
    probe_at_start(probe, mac.startup(), &mut std::thread::sleep)
}

/// What the capture thread needs, built on that thread (FSEvents handles
/// are not `Send`).
pub type Sources<S, W, F> = Box<dyn FnOnce() -> (S, W, F) + Send>;

/// Platform hooks of a run.
pub struct Platform<S, W, F> {
    /// Builds the process source, watcher and FSEvents trigger.
    pub sources: Sources<S, W, F>,
    /// Resource usage sampler for `sensor.health`.
    pub usage: fn() -> Usage,
    /// Operating system description for `sensor.started`.
    pub os: String,
}

impl<S, W, F> std::fmt::Debug for Platform<S, W, F> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Platform")
            .field("os", &self.os)
            .finish_non_exhaustive()
    }
}

/// Runs the user-space sensor until `stop` is set (or the pipeline ends).
/// `startup` is the result of [`decide`].
pub fn run<P, S, W, F>(
    cfg: Config,
    mac: &MacSettings,
    startup: Startup,
    probe: &mut P,
    platform: Platform<S, W, F>,
    stop: Arc<AtomicBool>,
) -> Result<Outcome>
where
    P: EndpointSecurityProbe,
    S: ProcessSource + 'static,
    W: ProcWatcher + 'static,
    F: FsTrigger + 'static,
{
    let reason = match &startup {
        Startup::EndpointSecurity => return Ok(Outcome::Deferred(startup.reason())),
        Startup::Userspace(r) => r.code(),
    };
    undenia_sensor_core::secure_file::ensure_private_dir(&cfg.sensor.state_dir)?;
    let lock_file = lock_path(&cfg.sensor.state_dir);
    let Some(lock) = CaptureLock::try_acquire(&lock_file)
        .map_err(|e| MacError::Runtime(format!("{}: {e}", lock_file.display())))?
    else {
        // The extension started its core in the meantime.
        if probe.capture_held_elsewhere() {
            return Ok(Outcome::Deferred("endpoint_security_running"));
        }
        return Err(MacError::Runtime(
            "another process holds the capture lock".into(),
        ));
    };
    tracing::info!(
        mode = CaptureMode::Userspace.as_str(),
        reason,
        "capturing in user space (best effort)"
    );

    let sensor = runtime::load_identity(&cfg, true)?;
    let secrets = runtime::load_secrets(&cfg, true)?;
    let transport = runtime::build_transport(&cfg, sensor)?;
    let rules = cfg.rule_set()?;
    let limits = ScanLimits {
        max_tracked: cfg.agents.max_tracked_processes,
        file_reads: cfg.capture.file_reads,
        ..ScanLimits::default()
    };
    let settings = LoopSettings {
        poll_interval: Duration::from_millis(mac.poll_interval_ms),
        ..LoopSettings::default()
    };
    let mut pcfg = runtime::pipeline_config(&cfg, platform.os.clone());
    pcfg.capture_mode = Some(CaptureMode::Userspace.as_str().into());
    pcfg.best_effort_modes = crate::capture_mode::BEST_EFFORT_MODES
        .iter()
        .map(|m| (*m).to_owned())
        .collect();
    pcfg.usage = platform.usage;

    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .thread_name("undenia-worker")
        .enable_all()
        .build()
        .map_err(|e| MacError::Runtime(e.to_string()))?;
    let result = rt.block_on(async move {
        let listeners = runtime::bind_listeners(&cfg)?;
        let running = runtime::start(StartArgs {
            config: cfg.clone(),
            sensor,
            secrets,
            transport,
            listeners,
            os: platform.os,
            uploader: None,
            pipeline: Some(pcfg),
            capture_mode: None,
        })?;
        tracing::info!(sensor = %sensor, "sensor started");
        let sender = running.sender();
        let loop_stop = Arc::new(AtomicBool::new(false));
        let thread_stop = loop_stop.clone();
        let sources = platform.sources;
        let me = std::process::id();
        let capture = std::thread::Builder::new()
            .name("undenia-capture".into())
            .spawn(move || {
                let (mut src, mut watcher, mut fs) = sources();
                let mut scanner = userspace::Scanner::new(rules, limits, me);
                userspace::run(
                    &mut src,
                    &mut watcher,
                    &mut fs,
                    &mut scanner,
                    settings,
                    &thread_stop,
                    // A full queue drops the observation (the core counts
                    // it and records a sensor.gap); only a stopped pipeline
                    // ends the loop.
                    &mut |o| sender.send(o),
                );
            })
            .map_err(|e| MacError::Runtime(e.to_string()))?;
        let reason = loop {
            if stop.load(Ordering::Relaxed) {
                break "stop requested".to_owned();
            }
            if running.pipeline_finished() {
                break "pipeline stopped".to_owned();
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        };
        tracing::info!(%reason, "stopping");
        loop_stop.store(true, Ordering::Relaxed);
        let joined = tokio::task::spawn_blocking(move || capture.join()).await;
        if !matches!(joined, Ok(Ok(()))) {
            tracing::warn!("capture thread did not end cleanly");
        }
        running.stop(&reason).await?;
        Ok::<_, MacError>(Outcome::Stopped(reason))
    });
    rt.shutdown_timeout(Duration::from_secs(5));
    drop(lock);
    result
}
