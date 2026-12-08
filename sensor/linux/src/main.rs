// SPDX-License-Identifier: Apache-2.0

//! `undenia-sensor`: the Undenia sensor for Linux.

#![forbid(unsafe_code)]

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand};

/// Undenia sensor for Linux: records what AI agents do on this machine.
#[derive(Parser, Debug)]
#[command(version, about)]
struct Cli {
    /// Configuration file.
    #[arg(long, short, global = true, default_value = "/etc/undenia/sensor.toml")]
    config: PathBuf,
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand, Debug)]
enum Command {
    /// Run the sensor (as root or with CAP_BPF, CAP_PERFMON, CAP_SYS_RESOURCE,
    /// CAP_DAC_READ_SEARCH; privileges are dropped after loading).
    Run,
    /// Create the sensor id, keys and directories, and print the sensor id
    /// and public key for enrollment.
    Init,
    /// Validate the configuration and exit.
    CheckConfig,
    /// Exit 0 if the running sensor is live and its chain has started (for
    /// liveness and readiness probes; reads the status file, opens no port).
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
        .init();
    let r = match cli.command {
        Command::CheckConfig => check_config(&cli.config),
        Command::Init => app::init(&cli.config),
        Command::Run => app::run(&cli.config),
        Command::Health => health(&cli.config),
    };
    match r {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            tracing::error!("{e}");
            ExitCode::FAILURE
        }
    }
}

fn health(path: &std::path::Path) -> Result<(), String> {
    let cfg = undenia_sensor_core::config::Config::load(path).map_err(|e| e.to_string())?;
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

fn check_config(path: &std::path::Path) -> Result<(), String> {
    let cfg = undenia_sensor_core::config::Config::load(path).map_err(|e| e.to_string())?;
    undenia_sensor_linux::settings::LinuxSettings::from_table(&cfg.platform)?;
    println!("configuration OK");
    Ok(())
}

#[cfg(not(target_os = "linux"))]
mod app {
    pub fn init(_: &std::path::Path) -> Result<(), String> {
        Err("undenia-sensor runs on Linux only".into())
    }
    pub fn run(_: &std::path::Path) -> Result<(), String> {
        Err("undenia-sensor runs on Linux only".into())
    }
}

#[cfg(target_os = "linux")]
mod app {
    use std::path::Path;
    use std::time::Duration;

    use undenia_sensor_core::config::{Config, UploadMode};
    use undenia_sensor_core::model::{Capture, Observed};
    use undenia_sensor_core::runtime::{self, StartArgs};
    use undenia_sensor_core::secure_file;
    use undenia_sensor_linux::assemble::Assembler;
    use undenia_sensor_linux::procfs::ProcFs;
    use undenia_sensor_linux::settings::LinuxSettings;
    use undenia_sensor_linux::{loader, privileges, source};

    fn e<E: std::fmt::Display>(x: E) -> String {
        x.to_string()
    }

    fn load(path: &Path) -> Result<(Config, LinuxSettings), String> {
        let cfg = Config::load(path).map_err(e)?;
        let lx = LinuxSettings::from_table(&cfg.platform)?;
        Ok((cfg, lx))
    }

    /// The user to switch to, when running as root.
    fn target_user(lx: &LinuxSettings) -> Result<Option<(u32, u32)>, String> {
        if lx.user.is_empty() || !rustix::process::geteuid().is_root() {
            return Ok(None);
        }
        privileges::lookup_user(&lx.user).map(Some).map_err(e)
    }

    /// Creates a private directory owned by the sensor user.
    fn owned_dir(path: &Path, owner: Option<(u32, u32)>) -> Result<(), String> {
        secure_file::ensure_private_dir(path).map_err(e)?;
        if let Some((uid, gid)) = owner {
            rustix::fs::chown(
                path,
                Some(rustix::fs::Uid::from_raw(uid)),
                Some(rustix::fs::Gid::from_raw(gid)),
            )
            .map_err(|x| format!("chown {}: {x}", path.display()))?;
        }
        Ok(())
    }

    fn prepare_dirs(cfg: &Config, owner: Option<(u32, u32)>) -> Result<(), String> {
        owned_dir(&cfg.buffer_dir(), owner)?;
        if cfg.upload.mode == UploadMode::File {
            if let Some(d) = &cfg.upload.dir {
                owned_dir(d, owner)?;
            }
        }
        Ok(())
    }

    pub fn init(path: &Path) -> Result<(), String> {
        let (cfg, lx) = load(path)?;
        let owner = target_user(&lx)?;
        let sensor = runtime::load_identity(&cfg, true).map_err(e)?;
        let secrets = runtime::load_secrets(&cfg, true).map_err(e)?;
        prepare_dirs(&cfg, owner)?;
        let pubkey = secrets.signer.public_key().to_b64();
        let pub_path = cfg.sensor.state_dir.join("sensor.pub");
        secure_file::write_atomic(&pub_path, format!("{pubkey}\n").as_bytes(), 0o644).map_err(e)?;
        println!(
            "{}",
            serde_json::json!({"sensor": sensor.to_string(), "public_key": pubkey})
        );
        Ok(())
    }

    fn bpf_object(lx: &LinuxSettings) -> Result<Vec<u8>, String> {
        #[cfg(undenia_embedded_bpf)]
        {
            let _ = lx;
            static OBJ: &[u8] =
                aya::include_bytes_aligned!(concat!(env!("OUT_DIR"), "/undenia-sensor.bpf.o"));
            Ok(OBJ.to_vec())
        }
        #[cfg(not(undenia_embedded_bpf))]
        {
            loader::read_object(&lx.bpf_object).map_err(e)
        }
    }

    pub fn run(path: &Path) -> Result<(), String> {
        let (cfg, lx) = load(path)?;
        privileges::check_load_capabilities().map_err(e)?;
        let owner = target_user(&lx)?;
        let me = std::process::id();

        // 1. Secrets, transport and sockets, while privileged.
        let sensor = runtime::load_identity(&cfg, true).map_err(e)?;
        let secrets = runtime::load_secrets(&cfg, true).map_err(e)?;
        prepare_dirs(&cfg, owner)?;
        let transport = runtime::build_transport(&cfg, sensor).map_err(e)?;
        let listeners = runtime::bind_listeners(&cfg).map_err(e)?;

        // 2. eBPF programs.
        let object = bpf_object(&lx)?;
        let probes = loader::load(
            &object,
            me,
            lx.ring_buffer_bytes,
            cfg.agents.max_tracked_processes as u32,
        )
        .map_err(e)?;
        drop(object);
        tracing::info!(attached = probes.attached.len(), skipped = ?probes.skipped, "eBPF programs attached");
        let loader::Probes {
            ebpf,
            ring,
            mut tracked,
            drops,
            ..
        } = probes;

        // 3. Agents already running.
        let rules = cfg.rule_set().map_err(e)?;
        let procfs = ProcFs::default();
        let existing = procfs.scan_agents(&rules, me);
        source::seed_tracked(&mut tracked, existing.iter().map(|x| x.pid));
        if !existing.is_empty() {
            tracing::info!(
                processes = existing.len(),
                "agent processes already running"
            );
        }

        // 4. Drop privileges (single-threaded here).
        let groups = match (
            &owner,
            undenia_sensor_core::sdk::resolve_group(&cfg.sdk.group),
        ) {
            (Some(_), Some(g)) => vec![g],
            _ => Vec::new(),
        };
        privileges::drop_privileges(owner.map(|(u, g)| (u, g, groups))).map_err(e)?;
        tracing::info!(user = %lx.user, "privileges dropped");

        // 5. Run.
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .thread_name("undenia-worker")
            .enable_all()
            .build()
            .map_err(e)?;
        rt.block_on(async move {
            let running = runtime::start(StartArgs {
                config: cfg.clone(),
                sensor,
                secrets,
                transport,
                listeners,
                os: os_description(),
                uploader: None,
                pipeline: None,
            })
            .map_err(e)?;
            tracing::info!(sensor = %sensor, "sensor started");
            let sender = running.sender();
            for x in existing {
                sender.send(Observed {
                    time: undenia_sensor_core::ids::now(),
                    capture: Capture::Exec(x),
                });
            }
            let (stop_tx, stop_rx) = tokio::sync::watch::channel(false);
            let asm = Assembler::new(rules, procfs);
            let src = tokio::spawn(source::run(ring, tracked, drops, asm, sender, stop_rx));
            let reason = wait_for_stop(&running).await;
            tracing::info!(%reason, "stopping");
            // Let the ring buffer deliver what the kernel already queued
            // (for instance the record of the signal that stops us).
            tokio::time::sleep(Duration::from_millis(200)).await;
            let r = running.stop(&reason).await.map_err(e);
            let _ = stop_tx.send(true);
            let _ = src.await;
            drop(ebpf);
            r
        })
    }

    async fn wait_for_stop(running: &runtime::Running) -> String {
        use tokio::signal::unix::{signal, SignalKind};
        let mut term = match signal(SignalKind::terminate()) {
            Ok(s) => s,
            Err(_) => return "signal setup failed".into(),
        };
        let mut int = match signal(SignalKind::interrupt()) {
            Ok(s) => s,
            Err(_) => return "signal setup failed".into(),
        };
        let mut check = tokio::time::interval(Duration::from_secs(1));
        loop {
            tokio::select! {
                _ = term.recv() => return "SIGTERM".into(),
                _ = int.recv() => return "SIGINT".into(),
                _ = check.tick() => {
                    if running.pipeline_finished() {
                        return "pipeline stopped".into();
                    }
                }
            }
        }
    }

    fn os_description() -> String {
        let u = rustix::system::uname();
        format!(
            "linux {} {}",
            u.release().to_string_lossy(),
            u.machine().to_string_lossy()
        )
    }
}
