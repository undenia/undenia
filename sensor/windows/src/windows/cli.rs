// SPDX-License-Identifier: Apache-2.0

//! Command line of `undenia-sensor.exe`.

use std::path::PathBuf;
use std::process::ExitCode;

use tokio::sync::watch;

use super::run::{self, StopReason};
use crate::error::{Result, WinError};

const USAGE: &str =
    "usage: undenia-sensor.exe <service | run | check | pubkey | version> [--config PATH]";

fn config_arg(args: &[String]) -> Result<Option<PathBuf>> {
    match args {
        [] => Ok(None),
        [flag, path] if flag == "--config" => Ok(Some(PathBuf::from(path))),
        _ => Err(WinError::Config(USAGE.into())),
    }
}

fn init_logging() {
    let filter = std::env::var("UNDENIA_LOG").unwrap_or_else(|_| "info".into());
    let level = match filter.as_str() {
        "error" => tracing::Level::ERROR,
        "warn" => tracing::Level::WARN,
        "debug" => tracing::Level::DEBUG,
        "trace" => tracing::Level::TRACE,
        _ => tracing::Level::INFO,
    };
    let _ = tracing_subscriber::fmt()
        .with_max_level(level)
        .with_writer(std::io::stderr)
        .try_init();
}

fn console(config: Option<PathBuf>) -> Result<()> {
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .map_err(|e| WinError::io("starting the runtime", e))?;
    rt.block_on(async move {
        let (tx, rx) = watch::channel(None);
        tokio::spawn(async move {
            if tokio::signal::ctrl_c().await.is_ok() {
                let _ = tx.send(Some(StopReason::Console));
            }
        });
        run::run(config.as_deref(), rx, || {
            tracing::info!("sensor running; Ctrl+C to stop")
        })
        .await
    })
}

fn dispatch(args: &[String]) -> Result<()> {
    let Some(cmd) = args.first() else {
        return Err(WinError::Config(USAGE.into()));
    };
    let rest = &args[1..];
    match cmd.as_str() {
        "service" => super::service::dispatch(),
        "run" => console(config_arg(rest)?),
        "check" => {
            let (cfg, _, path) = run::load_config(config_arg(rest)?.as_deref())?;
            println!(
                "{}: valid (upload mode {:?}, SDK pipe {})",
                path.display(),
                cfg.core.upload.mode,
                cfg.windows.pipe_name
            );
            Ok(())
        }
        "pubkey" => {
            let (cfg, folders, _) = run::load_config(config_arg(rest)?.as_deref())?;
            let s = run::load_secrets(&cfg, &folders)?;
            println!("{}", s.signer.public_key().to_b64());
            Ok(())
        }
        "version" => {
            println!("undenia-sensor {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        _ => Err(WinError::Config(USAGE.into())),
    }
}

/// Entry point.
pub fn main() -> ExitCode {
    init_logging();
    let args: Vec<String> = std::env::args().skip(1).collect();
    match dispatch(&args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("undenia-sensor: {e}");
            ExitCode::FAILURE
        }
    }
}
