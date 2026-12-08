// SPDX-License-Identifier: Apache-2.0

//! `undenia-server`: the Undenia Community server.

#![forbid(unsafe_code)]

use std::io::BufRead;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand};
use undenia_server::config::Config;
use utoipa::OpenApi;

/// Undenia Community server: self-hosted ingestion, verification, detection
/// and dashboard for AI agent evidence.
#[derive(Parser)]
#[command(version, about)]
struct Cli {
    /// Configuration file (TOML). Defaults apply when absent.
    #[arg(long, short, env = "UNDENIA_CONFIG", global = true)]
    config: Option<PathBuf>,
    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Subcommand)]
enum Command {
    /// Run the server (default).
    Serve,
    /// Validate the configuration and exit.
    CheckConfig,
    /// Manage accounts.
    User {
        #[command(subcommand)]
        action: UserAction,
    },
    /// Write a consistent copy of the database (safe while running).
    Backup {
        /// Destination file (must not exist).
        dest: PathBuf,
    },
    /// Print the OpenAPI description of the REST API.
    Openapi,
    /// Print the first-run setup token (until the first account exists).
    PrintSetupToken,
}

#[derive(Subcommand)]
enum UserAction {
    /// Create an account. The password is read from standard input.
    Add {
        /// Username.
        username: String,
        /// Give the administrator role.
        #[arg(long)]
        admin: bool,
    },
}

fn load_config(path: Option<&PathBuf>) -> Result<Config, String> {
    match path {
        Some(p) => Config::load(p).map_err(|e| e.to_string()),
        None => Config::parse("").map_err(|e| e.to_string()),
    }
}

fn init_logging(level: &str) {
    let filter = tracing_subscriber::EnvFilter::try_from_default_env()
        .or_else(|_| tracing_subscriber::EnvFilter::try_new(level))
        .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info"));
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_target(false)
        .with_ansi(std::io::IsTerminal::is_terminal(&std::io::stdout()))
        .init();
}

async fn add_user(cfg: &Config, username: &str, admin: bool) -> Result<(), String> {
    use undenia_server::auth::{check_password_policy, check_username, hash_password};
    check_username(username).map_err(|_| "invalid username".to_string())?;
    let mut password = String::new();
    std::io::stdin()
        .lock()
        .read_line(&mut password)
        .map_err(|e| e.to_string())?;
    let password = password.trim_end_matches(['\r', '\n']);
    check_password_policy(password).map_err(|_| {
        format!(
            "the password must have {} to 256 characters",
            undenia_server::auth::MIN_PASSWORD_CHARS
        )
    })?;
    let hash = hash_password(password).map_err(|_| "cannot hash the password".to_string())?;
    undenia_server::tls::create_private_dir(&cfg.data_dir).map_err(|e| e.to_string())?;
    let pool = undenia_server::db::open(&cfg.database_path())
        .await
        .map_err(|e| e.to_string())?;
    let r = sqlx::query(
        "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?) ON CONFLICT (username) DO NOTHING",
    )
    .bind(username)
    .bind(hash)
    .bind(if admin { "admin" } else { "member" })
    .bind(undenia_server::util::now_ms())
    .execute(&pool)
    .await
    .map_err(|e| e.to_string())?;
    if r.rows_affected() == 0 {
        return Err("this username already exists".into());
    }
    undenia_server::db::audit(
        &pool,
        "cli",
        "user.created",
        username,
        serde_json::json!({"admin": admin}),
    )
    .await
    .map_err(|e| e.to_string())?;
    Ok(())
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let cfg = match load_config(cli.config.as_ref()) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("error: {e}");
            return ExitCode::from(2);
        }
    };
    let rt = match tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
    {
        Ok(rt) => rt,
        Err(e) => {
            eprintln!("error: cannot start the runtime: {e}");
            return ExitCode::FAILURE;
        }
    };
    let result: Result<(), String> = match cli.command.unwrap_or(Command::Serve) {
        Command::Serve => {
            init_logging(&cfg.log.level);
            rt.block_on(undenia_server::app::run(cfg))
                .map_err(|e| e.to_string())
        }
        Command::CheckConfig => {
            println!("configuration is valid");
            Ok(())
        }
        Command::User {
            action: UserAction::Add { username, admin },
        } => rt.block_on(add_user(&cfg, &username, admin)).map(|()| {
            println!("account {username} created");
        }),
        Command::Backup { dest } => rt.block_on(async {
            if dest.exists() {
                return Err(format!("{} already exists", dest.display()));
            }
            let pool = undenia_server::db::open(&cfg.database_path())
                .await
                .map_err(|e| e.to_string())?;
            undenia_server::db::backup(&pool, &dest)
                .await
                .map_err(|e| e.to_string())?;
            println!("backup written to {}", dest.display());
            Ok(())
        }),
        Command::PrintSetupToken => match std::fs::read_to_string(cfg.data_dir.join("setup-token"))
        {
            Ok(t) => {
                println!("{}", t.trim());
                Ok(())
            }
            Err(_) => Err(
                "no setup token: an account already exists, or the server has not started yet"
                    .into(),
            ),
        },
        Command::Openapi => {
            match serde_json::to_string_pretty(&undenia_server::api::ApiDoc::openapi()) {
                Ok(s) => {
                    println!("{s}");
                    Ok(())
                }
                Err(e) => Err(e.to_string()),
            }
        }
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("error: {e}");
            ExitCode::FAILURE
        }
    }
}
