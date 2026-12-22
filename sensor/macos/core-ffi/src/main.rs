// SPDX-License-Identifier: Apache-2.0

//! `undenia-sensor` for macOS: the user-space sensor daemon.
//!
//! Installed as `/Library/Application Support/Undenia/bin/undenia-sensor`
//! and run by launchd (`com.undenia.sensor`). Captures with public
//! interfaces only; defers to the Endpoint Security extension when it runs.

#![forbid(unsafe_code)]

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand};

/// Undenia sensor for macOS (user-space capture).
#[derive(Parser, Debug)]
#[command(name = "undenia-sensor", version, about)]
struct Cli {
    /// Configuration file.
    #[arg(
        long,
        short,
        global = true,
        default_value = "/Library/Application Support/Undenia/config.toml"
    )]
    config: PathBuf,
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand, Debug)]
enum Command {
    /// Run the sensor (as root, from launchd). Exits successfully at once
    /// when the Endpoint Security extension captures on this Mac.
    Run,
    /// Detect the capture mode, print it as JSON with what the mode
    /// captures, and exit (changes nothing).
    Probe,
    /// Create the sensor id, keys and folders, and print the sensor id and
    /// public key for enrolment.
    Init,
    /// Validate the configuration and exit.
    CheckConfig,
    /// Obtain the mutual TLS client certificate with a single-use enrolment
    /// token, and write it with a new TLS key under `<state_dir>/tls`.
    /// Creates the sensor id and keys if needed. The token is read from a
    /// file or standard input, never from the command line.
    Enroll {
        /// Enrolment service: the platform API base URL (https://…) or the
        /// community server (https://host:8443).
        #[arg(long)]
        url: String,
        /// File holding the single-use token, or `-` for standard input.
        #[arg(long, value_name = "PATH")]
        token_file: PathBuf,
        /// CA bundle (PEM) that signs the service certificate; system roots
        /// when absent.
        #[arg(long, value_name = "PEM")]
        ca_file: Option<PathBuf>,
        /// Request format: the Undenia platform or a community server.
        #[arg(long, default_value = "platform", value_parser = ["platform", "community"])]
        api: String,
        /// Replace an existing client key and certificate.
        #[arg(long)]
        force: bool,
    },
    /// Exit 0 if the running sensor is live and its chain has started.
    Health,
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_env("UNDENIA_LOG")
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .with_writer(std::io::stderr)
        .with_target(false)
        .with_ansi(false)
        .init();
    let r = match cli.command {
        Command::Run => app::run(&cli.config),
        Command::Probe => app::probe(&cli.config),
        Command::Init => app::init(&cli.config),
        Command::CheckConfig => app::check_config(&cli.config),
        Command::Health => app::health(&cli.config),
        Command::Enroll {
            ref url,
            ref token_file,
            ref ca_file,
            ref api,
            force,
        } => app::enroll(
            &cli.config,
            url,
            token_file,
            ca_file.clone(),
            api == "community",
            force,
        ),
    };
    match r {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            tracing::error!("{e}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(not(target_os = "macos"))]
mod app {
    use std::path::Path;

    const ONLY: &str = "undenia-sensor-macos runs on macOS only";

    pub fn run(_: &Path) -> Result<(), String> {
        Err(ONLY.into())
    }
    pub fn probe(_: &Path) -> Result<(), String> {
        Err(ONLY.into())
    }
    pub fn init(_: &Path) -> Result<(), String> {
        Err(ONLY.into())
    }
    pub fn check_config(path: &Path) -> Result<(), String> {
        undenia_sensor_macos::daemon_config_check(path)
    }
    pub fn health(_: &Path) -> Result<(), String> {
        Err(ONLY.into())
    }
    pub fn enroll(
        _: &Path,
        _: &str,
        _: &Path,
        _: Option<std::path::PathBuf>,
        _: bool,
        _: bool,
    ) -> Result<(), String> {
        Err(ONLY.into())
    }
}

#[cfg(target_os = "macos")]
mod app {
    use std::path::Path;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::Arc;

    use undenia_sensor_core::runtime;
    use undenia_sensor_core::secure_file;
    use undenia_sensor_macos::capture_lock::lock_path;
    use undenia_sensor_macos::capture_mode::Startup;
    use undenia_sensor_macos::daemon::{self, Outcome, Platform};
    use undenia_sensor_macos::macos::{
        fsevents::FsEvents, kqueue::Kqueue, libproc::LibProc, probe::SystemProbe, usage,
    };
    use undenia_sensor_macos::userspace::{NoTrigger, NoWatcher, COVERAGE};

    fn e<E: std::fmt::Display>(x: E) -> String {
        x.to_string()
    }

    fn os_description() -> String {
        let release = std::process::Command::new("/usr/bin/sw_vers")
            .arg("-productVersion")
            .output()
            .ok()
            .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_owned())
            .filter(|v| !v.is_empty() && v.len() < 32)
            .unwrap_or_else(|| "unknown".into());
        format!("macos {release} {}", std::env::consts::ARCH)
    }

    pub fn probe(path: &Path) -> Result<(), String> {
        let (cfg, mac) = daemon::load(path).map_err(e)?;
        let mut probe = SystemProbe::new(lock_path(&cfg.sensor.state_dir));
        let s = daemon::decide(&mut probe, &mac);
        let coverage: Vec<_> = COVERAGE
            .iter()
            .map(|c| {
                serde_json::json!({
                    "kind": c.kind,
                    "userspace": c.userspace,
                    "endpoint_security_adds": c.endpoint_security,
                })
            })
            .collect();
        println!(
            "{}",
            serde_json::json!({
                "capture_mode": s.mode().as_str(),
                "completeness": if s.mode().best_effort() { "best_effort" } else { "exhaustive" },
                "reason": s.reason(),
                "detail": match &s {
                    Startup::Userspace(r) => format!("{r:?}"),
                    Startup::EndpointSecurity => String::new(),
                },
                "coverage": coverage,
            })
        );
        Ok(())
    }

    pub fn init(path: &Path) -> Result<(), String> {
        let (cfg, _) = daemon::load(path).map_err(e)?;
        secure_file::ensure_private_dir(&cfg.sensor.state_dir).map_err(e)?;
        let sensor = runtime::load_identity(&cfg, true).map_err(e)?;
        let secrets = runtime::load_secrets(&cfg, true).map_err(e)?;
        let pubkey = secrets.signer.public_key().to_b64();
        let pub_path = cfg.sensor.state_dir.join("sensor.pub");
        secure_file::write_atomic(&pub_path, format!("{pubkey}\n").as_bytes(), 0o644).map_err(e)?;
        println!(
            "{}",
            serde_json::json!({"sensor": sensor.to_string(), "public_key": pubkey})
        );
        Ok(())
    }

    pub fn check_config(path: &Path) -> Result<(), String> {
        undenia_sensor_macos::daemon_config_check(path)
    }

    pub fn health(path: &Path) -> Result<(), String> {
        let (cfg, _) = daemon::load(path).map_err(e)?;
        let status = cfg
            .buffer_dir()
            .join(undenia_sensor_core::health::STATUS_FILE);
        let summary = undenia_sensor_core::health::check_status_file(
            &status,
            undenia_sensor_core::ids::unix_ms(),
            15_000,
        )?;
        println!("{summary}");
        Ok(())
    }

    pub fn enroll(
        config: &Path,
        url: &str,
        token_file: &Path,
        ca_file: Option<std::path::PathBuf>,
        community: bool,
        force: bool,
    ) -> Result<(), String> {
        use undenia_sensor_core::enroll::{self as en, EnrollApi, EnrollRequest};
        let (cfg, _) = daemon::load(config).map_err(e)?;
        secure_file::ensure_private_dir(&cfg.sensor.state_dir).map_err(e)?;
        let token = en::read_token(token_file).map_err(e)?;
        let sensor = runtime::load_identity(&cfg, true).map_err(e)?;
        let secrets = runtime::load_secrets(&cfg, true).map_err(e)?;
        let req = EnrollRequest {
            url: url.to_owned(),
            api: if community {
                EnrollApi::Community
            } else {
                EnrollApi::Platform
            },
            ca_file,
            tls_dir: cfg.sensor.state_dir.join("tls"),
            force,
            host: cfg.sensor.host.clone().unwrap_or_else(runtime::hostname),
            os: "macos".to_owned(),
            timeout: std::time::Duration::from_secs(30),
        };
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(e)?;
        let out = rt
            .block_on(en::enroll(&req, &token, &sensor, secrets.signer.as_ref()))
            .map_err(e)?;
        println!(
            "{}",
            serde_json::json!({
                "sensor": sensor.to_string(),
                "public_key": secrets.signer.public_key().to_b64(),
                "key_file": out.key_file,
                "cert_file": out.cert_file,
                "ca_file": out.ca_file,
            })
        );
        Ok(())
    }

    pub fn run(path: &Path) -> Result<(), String> {
        let (cfg, mac) = daemon::load(path).map_err(e)?;
        let mut probe = SystemProbe::new(lock_path(&cfg.sensor.state_dir));
        let startup = daemon::decide(&mut probe, &mac);
        match &startup {
            Startup::EndpointSecurity => {
                tracing::info!(
                    "the Endpoint Security extension captures on this Mac: nothing to do"
                );
                return Ok(());
            }
            Startup::Userspace(r) => {
                tracing::info!(reason = r.code(), "Endpoint Security not available");
            }
        }
        let stop = Arc::new(AtomicBool::new(false));
        for sig in [libc_sigterm(), libc_sigint()] {
            signal_flag(sig, stop.clone())?;
        }
        let (use_kqueue, use_fsevents) = (mac.kqueue, mac.fsevents);
        let platform = Platform {
            sources: Box::new(move || {
                let watcher: Box<dyn undenia_sensor_macos::userspace::ProcWatcher> =
                    match (use_kqueue, Kqueue::new()) {
                        (true, Ok(k)) => Box::new(k),
                        (true, Err(err)) => {
                            tracing::warn!(error = %err, "kqueue unavailable: polling only");
                            Box::new(NoWatcher)
                        }
                        (false, _) => Box::new(NoWatcher),
                    };
                let fs: Box<dyn undenia_sensor_macos::userspace::FsTrigger> = if use_fsevents {
                    Box::new(FsEvents::new())
                } else {
                    Box::new(NoTrigger)
                };
                (LibProc, watcher, fs)
            }),
            usage: usage::sample,
            os: os_description(),
        };
        match daemon::run(cfg, &mac, startup, &mut probe, platform, stop).map_err(e)? {
            Outcome::Deferred(why) => tracing::info!(reason = why, "deferring to the extension"),
            Outcome::Stopped(why) => tracing::info!(reason = %why, "stopped"),
        }
        Ok(())
    }

    fn libc_sigterm() -> i32 {
        15
    }

    fn libc_sigint() -> i32 {
        2
    }

    /// Sets `flag` when the signal arrives (a thread waits on a small
    /// Tokio runtime so that no unsafe signal handler is needed).
    fn signal_flag(sig: i32, flag: Arc<AtomicBool>) -> Result<(), String> {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_io()
            .build()
            .map_err(e)?;
        let mut s = rt
            .block_on(async {
                tokio::signal::unix::signal(tokio::signal::unix::SignalKind::from_raw(sig))
            })
            .map_err(e)?;
        std::thread::Builder::new()
            .name(format!("undenia-signal-{sig}"))
            .spawn(move || {
                rt.block_on(s.recv());
                flag.store(true, Ordering::Relaxed);
            })
            .map_err(e)?;
        Ok(())
    }
}
