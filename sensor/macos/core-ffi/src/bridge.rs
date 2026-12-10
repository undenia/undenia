// SPDX-License-Identifier: Apache-2.0

//! Safe Rust API of the bridge: start the core inside the extension, submit
//! observations, stop.

use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};

use ed25519_dalek::SigningKey;
use undenia_sensor_core::config::Config;
use undenia_sensor_core::journal::JournalKey;
use undenia_sensor_core::keys::{CheckpointSigner, FileSigner};
use undenia_sensor_core::pipeline::CaptureSender;
use undenia_sensor_core::runtime::{self, Running, Secrets, StartArgs};
use undenia_sensor_core::stats::Stats;
use zeroize::Zeroizing;

use crate::error::{MacError, Result};
use crate::observation::{self, Prefilter};

/// A running sensor core.
pub struct Sensor {
    rt: tokio::runtime::Runtime,
    /// Capture lock of the state folder, held while the core runs (the
    /// user-space daemon defers to the extension while it is held).
    #[cfg(unix)]
    _lock: crate::capture_lock::CaptureLock,
    running: Option<Running>,
    sender: CaptureSender,
    prefilter: Mutex<Prefilter>,
    stats: Arc<Stats>,
    /// Sensor id.
    pub sensor_id: String,
    /// Public key (base64url).
    pub public_key: String,
}

impl std::fmt::Debug for Sensor {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Sensor")
            .field("sensor_id", &self.sensor_id)
            .finish_non_exhaustive()
    }
}

/// Public key of a signing seed (base64url), to display at enrollment.
pub fn public_key(seed: &[u8; 32]) -> String {
    FileSigner::from_key(SigningKey::from_bytes(seed))
        .public_key()
        .to_b64()
}

impl Sensor {
    /// Starts the core. The secrets were unwrapped by the extension from its
    /// key store (Secure Enclave); they are copied into the core and the
    /// caller wipes its copies.
    pub fn start(
        config: Config,
        seed: &[u8; 32],
        journal_key: &[u8; 32],
        os: String,
    ) -> Result<Self> {
        #[cfg(unix)]
        let lock = {
            undenia_sensor_core::secure_file::ensure_private_dir(&config.sensor.state_dir)?;
            let path = crate::capture_lock::lock_path(&config.sensor.state_dir);
            crate::capture_lock::CaptureLock::try_acquire(&path)
                .map_err(|e| MacError::Runtime(format!("{}: {e}", path.display())))?
                .ok_or_else(|| {
                    MacError::Runtime(
                        "the user-space sensor holds the capture lock: stop it first".into(),
                    )
                })?
        };
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .thread_name("undenia-core")
            .enable_all()
            .build()
            .map_err(|e| MacError::Runtime(e.to_string()))?;
        let seed = Zeroizing::new(*seed);
        let signer: Arc<dyn CheckpointSigner> =
            Arc::new(FileSigner::from_key(SigningKey::from_bytes(&seed)));
        let public_key = signer.public_key().to_b64();
        let secrets = Secrets {
            signer,
            journal_key: JournalKey::from_bytes(*journal_key),
        };
        let sensor = runtime::load_identity(&config, true)?;
        let transport = runtime::build_transport(&config, sensor)?;
        let rules = config.rule_set()?;
        let max_tracked = config.agents.max_tracked_processes;
        let running = {
            let _guard = rt.enter();
            let listeners = runtime::bind_listeners(&config)?;
            runtime::start(StartArgs {
                config,
                sensor,
                secrets,
                transport,
                listeners,
                os,
                uploader: None,
                pipeline: None,
                capture_mode: Some(
                    crate::capture_mode::CaptureMode::EndpointSecurity
                        .as_str()
                        .into(),
                ),
            })?
        };
        let sender = running.sender();
        let stats = running.stats.clone();
        Ok(Self {
            rt,
            #[cfg(unix)]
            _lock: lock,
            running: Some(running),
            sender,
            prefilter: Mutex::new(Prefilter::new(rules, max_tracked, std::process::id())),
            stats,
            sensor_id: sensor.to_string(),
            public_key,
        })
    }

    /// Submits one encoded observation. Returns whether it was forwarded to
    /// the core (`false`: dropped by the pre-filter).
    pub fn submit(&self, bytes: &[u8]) -> Result<bool> {
        let o = observation::decode(bytes).map_err(|e| MacError::Argument(e.to_string()))?;
        let keep = self
            .prefilter
            .lock()
            .map_err(|_| MacError::Runtime("pre-filter lock poisoned".into()))?
            .keep(&o);
        if keep && !self.sender.send(o) {
            return Err(MacError::Runtime("the pipeline has stopped".into()));
        }
        Ok(keep)
    }

    /// Reports observations lost by the extension (e.g. events dropped by
    /// Endpoint Security under load).
    pub fn lost(&self, n: u64) {
        self.sender.lost(n);
    }

    /// Whether the pipeline is still running.
    pub fn healthy(&self) -> bool {
        self.running
            .as_ref()
            .is_some_and(|r| !r.pipeline_finished())
    }

    /// Number of events recorded in the chain so far.
    pub fn recorded(&self) -> u64 {
        self.stats.recorded.load(Ordering::Relaxed)
    }

    /// Stops the core: `sensor.stopped` with `reason`, final checkpoint,
    /// upload drain.
    pub fn stop(mut self, reason: &str) -> Result<()> {
        let r = match self.running.take() {
            Some(r) => self.rt.block_on(r.stop(reason)).map_err(MacError::from),
            None => Ok(()),
        };
        self.rt.shutdown_timeout(std::time::Duration::from_secs(5));
        r
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn start_submit_stop() {
        let d = tempfile::tempdir().unwrap();
        let export = d.path().join("export");
        let cfg = crate::config::parse(&format!(
            "[sensor]\nstate_dir = {:?}\n[upload]\nmode = \"file\"\ndir = {:?}\n[sdk]\nenabled = false\n",
            d.path().join("state"),
            export
        ))
        .unwrap();
        let s = Sensor::start(cfg.clone(), &[7; 32], &[9; 32], "macos test".into()).unwrap();
        assert_eq!(s.public_key, public_key(&[7; 32]));
        assert_eq!(s.stats.capture_mode().as_deref(), Some("endpoint-security"));
        // A second capture on the same state folder is refused.
        #[cfg(unix)]
        assert!(Sensor::start(cfg, &[7; 32], &[9; 32], "macos test".into()).is_err());
        assert!(s.healthy());
        assert!(s.submit(br#"{"type":"exec","time_ns":1,"pid":4242,"ppid":1,"uid":501,"path":"/opt/bin/claude","argv":["claude"]}"#).unwrap());
        assert!(s
            .submit(br#"{"type":"file","time_ns":2,"pid":4242,"action":"write","path":"/tmp/a"}"#)
            .unwrap());
        assert!(!s
            .submit(br#"{"type":"file","time_ns":2,"pid":7,"action":"write","path":"/tmp/a"}"#)
            .unwrap());
        assert!(s.submit(b"{").is_err());
        s.lost(0);
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        while s.recorded() < 2 && std::time::Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(s.recorded() >= 2);
        s.stop("test").unwrap();
    }
}
