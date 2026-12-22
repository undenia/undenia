// SPDX-License-Identifier: Apache-2.0

//! `undenia-gateway` command line.

#![forbid(unsafe_code)]

use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use clap::{Parser, Subcommand, ValueEnum};
use undenia_gateway::config::Config;
use undenia_gateway::secret::{random_bytes, Secret};
use undenia_gateway::server::{init_crypto, Gateway};
use undenia_gateway::token::TokenAuthority;
use undenia_gateway::token_file::{format_token, TokenFormat, TokenSource};

#[derive(Parser)]
#[command(
    name = "undenia-gateway",
    version,
    about = "LLM and MCP gateway that records evidence for Undenia"
)]
struct Cli {
    /// Log format (logs always go to stderr).
    #[arg(long, value_enum, default_value_t = LogFormat::Text, global = true)]
    log_format: LogFormat,
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Clone, Copy, ValueEnum)]
enum LogFormat {
    Text,
    Json,
}

#[derive(Subcommand)]
enum Cmd {
    /// Run the gateway (alias: `run`).
    #[command(alias = "run")]
    Serve {
        /// Configuration file.
        #[arg(long, short)]
        config: PathBuf,
    },
    /// Validate a configuration (and its policy file) without starting.
    CheckConfig {
        /// Configuration file.
        #[arg(long, short)]
        config: PathBuf,
    },
    /// Print a new random 32-byte key (base64url) for signing, tokens or bodies.
    Keygen,
    /// Issue a short-lived gateway token for an agent.
    Token {
        /// Configuration file (for the token key and the maximum lifetime).
        #[arg(long, short)]
        config: PathBuf,
        /// Agent identifier (a-z, 0-9, '_', '-', '.').
        #[arg(long)]
        agent: String,
        /// Agent display name.
        #[arg(long, default_value = "")]
        name: String,
        /// Lifetime in seconds.
        #[arg(long, default_value_t = 3600)]
        ttl: u64,
        /// Output: the token alone, `NAME=<token>` (`--env-name`), or the
        /// `{"Authorization": "Bearer <token>"}` JSON of a headers helper.
        #[arg(long, value_enum, default_value_t = TokenOut::Raw)]
        format: TokenOut,
        /// Variable name used by `--format env`.
        #[arg(long, default_value = "UNDENIA_GATEWAY_TOKEN")]
        env_name: String,
        /// Write the token to this file (atomically, owner-only) instead of
        /// stdout: the token file read by `mcp-stdio --token-file` and
        /// `mcp-headers` (rotation for long-running clients).
        #[arg(long)]
        out: Option<PathBuf>,
    },
    /// Print the gateway sensor identifier (empty before the first start) and
    /// public key, for registration and for `undenia-verify --keys`.
    Identity {
        /// Configuration file.
        #[arg(long, short)]
        config: PathBuf,
    },
    /// Write the local journal as a JSON Lines export to stdout.
    Export {
        /// Configuration file.
        #[arg(long, short)]
        config: PathBuf,
    },
    /// Wrap a stdio MCP server: the agent runs this command instead of the
    /// server; tool calls are checked and recorded by the gateway.
    McpStdio {
        /// Server name used in events and policies.
        #[arg(long)]
        server: String,
        /// Gateway URL.
        #[arg(long, default_value = "http://127.0.0.1:8787")]
        gateway: String,
        /// Environment variable holding the agent's gateway token.
        #[arg(long, default_value = "UNDENIA_GATEWAY_TOKEN")]
        token_env: String,
        /// File holding the agent's gateway token, read again before each
        /// call (rotated tokens need no restart). Overrides `--token-env`.
        #[arg(long)]
        token_file: Option<PathBuf>,
        /// Longest wait for a human approval, in seconds.
        #[arg(long, default_value_t = 300)]
        approval_wait: u64,
        /// Server command and arguments, after `--`.
        #[arg(last = true, required = true)]
        command: Vec<String>,
    },
    /// Print the configuration snippet that routes an MCP client through the
    /// gateway: a stdio server wrapped by `mcp-stdio` (command after `--`) or
    /// a Streamable HTTP server of `mcp.servers` with the token header.
    McpConfig {
        /// Client: claude-code, claude-desktop, codex, gemini, cursor, vscode,
        /// copilot, cline, continue, goose, opencode, zed, windsurf.
        #[arg(long)]
        client: String,
        /// Server name used in events and policies.
        #[arg(long)]
        server: String,
        /// Gateway configuration (address, declared servers).
        #[arg(long, short)]
        config: Option<PathBuf>,
        /// Gateway URL seen by the client (default: from --config, else
        /// http://127.0.0.1:8787).
        #[arg(long)]
        gateway: Option<String>,
        /// Environment variable holding the gateway token on the client.
        #[arg(long, default_value = "UNDENIA_GATEWAY_TOKEN")]
        token_env: String,
        /// Token file on the client, kept fresh by a rotation job.
        #[arg(long)]
        token_file: Option<String>,
        /// Command that runs undenia-gateway on the client machine.
        #[arg(long, default_value = "undenia-gateway")]
        bin: String,
        /// Real stdio server command and arguments, after `--`.
        #[arg(last = true)]
        command: Vec<String>,
    },
    /// Print `{"Authorization": "Bearer <token>"}` from a token file: the
    /// headers helper of Claude Code (`headersHelper`) and Codex
    /// (`http_headers_helper`). Fails if the token has expired.
    McpHeaders {
        /// Token file written by `token --out`.
        #[arg(long)]
        token_file: PathBuf,
    },
}

#[derive(Clone, Copy, ValueEnum)]
enum TokenOut {
    Raw,
    Env,
    HeaderJson,
}

fn init_logs(format: LogFormat) {
    let filter = tracing_subscriber::EnvFilter::try_from_env("UNDENIA_LOG")
        .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info"));
    let b = tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(std::io::stderr);
    match format {
        LogFormat::Text => b.init(),
        LogFormat::Json => b.json().init(),
    }
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    init_logs(cli.log_format);
    init_crypto();
    let rt = match tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
    {
        Ok(rt) => rt,
        Err(e) => {
            eprintln!("error: cannot start runtime: {e}");
            return ExitCode::FAILURE;
        }
    };
    match rt.block_on(run(cli.cmd)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("error: {e}");
            ExitCode::FAILURE
        }
    }
}

async fn run(cmd: Cmd) -> Result<(), String> {
    match cmd {
        Cmd::Serve { config } => {
            let cfg = Config::load(&config).map_err(|e| e.to_string())?;
            let agent_addr = cfg.listen;
            let admin_addr = cfg.admin_listen;
            let grpc_addr = cfg.otlp.grpc_listen;
            let gw = Gateway::build(cfg).map_err(|e| e.to_string())?;
            let agent = tokio::net::TcpListener::bind(agent_addr)
                .await
                .map_err(|e| format!("cannot listen on {agent_addr}: {e}"))?;
            let admin = tokio::net::TcpListener::bind(admin_addr)
                .await
                .map_err(|e| format!("cannot listen on {admin_addr}: {e}"))?;
            let grpc = match grpc_addr {
                Some(a) => Some(
                    tokio::net::TcpListener::bind(a)
                        .await
                        .map_err(|e| format!("cannot listen on {a}: {e}"))?,
                ),
                None => None,
            };
            tracing::info!(
                %agent_addr, %admin_addr,
                sensor = %gw.state.rec.sensor(),
                "undenia-gateway listening"
            );
            let stop = gw.stop.clone();
            tokio::spawn(async move {
                wait_for_signal().await;
                tracing::info!("shutting down");
                stop.cancel();
            });
            if let Some(a) = grpc_addr {
                tracing::info!(otlp_grpc_addr = %a, "OTLP/gRPC listener");
            }
            gw.run_with_grpc(agent, admin, grpc)
                .await
                .map_err(|e| e.to_string())
        }
        Cmd::CheckConfig { config } => {
            let cfg = Config::load(&config).map_err(|e| e.to_string())?;
            undenia_gateway::redact::Redactor::new(&cfg.recording.redaction, Vec::new())
                .map_err(|e| e.to_string())?;
            println!(
                "configuration OK: {} upstream(s), {} MCP server(s), sink {}",
                cfg.upstreams.len(),
                cfg.mcp.servers.len(),
                match cfg.sink {
                    undenia_gateway::config::SinkConfig::None => "none",
                    undenia_gateway::config::SinkConfig::Grpc(_) => "grpc",
                    undenia_gateway::config::SinkConfig::Http(_) => "http",
                }
            );
            Ok(())
        }
        Cmd::Keygen => {
            let k = random_bytes::<32>().map_err(|e| e.to_string())?;
            println!("{}", URL_SAFE_NO_PAD.encode(k));
            Ok(())
        }
        Cmd::Token {
            config,
            agent,
            name,
            ttl,
            format,
            env_name,
            out,
        } => {
            let cfg = Config::load(&config).map_err(|e| e.to_string())?;
            let key = cfg.auth.token_key.load_key32().map_err(|e| e.to_string())?;
            let auth = TokenAuthority::new(key, None, cfg.auth.max_token_ttl_secs);
            let t = auth
                .issue(&agent, &name, ttl, undenia_gateway::util::now_secs())
                .map_err(|e| e.to_string())?;
            if let Some(path) = out {
                return undenia_gateway::token_file::write_token_file(&path, &t)
                    .map_err(|e| e.to_string());
            }
            let format = match format {
                TokenOut::Raw => TokenFormat::Raw,
                TokenOut::Env => TokenFormat::Env,
                TokenOut::HeaderJson => TokenFormat::HeaderJson,
            };
            println!("{}", format_token(&t, format, &env_name));
            Ok(())
        }
        Cmd::Identity { config } => {
            let cfg = Config::load(&config).map_err(|e| e.to_string())?;
            let seed = cfg
                .identity
                .signing_key
                .load_key32()
                .map_err(|e| e.to_string())?;
            let public = ed25519_dalek::SigningKey::from_bytes(&seed)
                .verifying_key()
                .to_bytes();
            let sensor = std::fs::read_to_string(cfg.data_dir.join("sensor_id"))
                .map(|s| s.trim().to_owned())
                .unwrap_or_default();
            let out = serde_json::json!({
                "sensor": sensor,
                "public_key": URL_SAFE_NO_PAD.encode(public),
            });
            println!("{out}");
            Ok(())
        }
        Cmd::Export { config } => {
            let cfg = Config::load(&config).map_err(|e| e.to_string())?;
            let bytes = undenia_gateway::recorder::export_dir(&cfg.data_dir.join("journal"))
                .map_err(|e| e.to_string())?;
            std::io::stdout()
                .write_all(&bytes)
                .map_err(|e| e.to_string())
        }
        Cmd::McpStdio {
            server,
            gateway,
            token_env,
            token_file,
            approval_wait,
            command,
        } => {
            let token = match token_file {
                Some(p) => TokenSource::File(p),
                None => std::env::var(&token_env)
                    .map(|v| TokenSource::Value(Secret::new(v)))
                    .map_err(|_| format!("environment variable {token_env} is not set"))?,
            };
            let mut it = command.into_iter();
            let program = it.next().ok_or("missing server command after --")?;
            undenia_gateway::mcp::run_stdio(
                server,
                gateway,
                token,
                Duration::from_secs(approval_wait.clamp(1, 24 * 3600)),
                program,
                it.collect(),
            )
            .await
            .map_err(|e| e.to_string())
        }
        Cmd::McpConfig {
            client,
            server,
            config,
            gateway,
            token_env,
            token_file,
            bin,
            command,
        } => {
            let snippet =
                undenia_gateway::mcp_config::run_cli(&undenia_gateway::mcp_config::CliArgs {
                    client,
                    server,
                    config,
                    gateway,
                    token_env,
                    token_file,
                    bin,
                    command,
                })?;
            eprintln!("# {}: {}", snippet.format.extension(), snippet.location);
            for n in &snippet.notes {
                eprintln!("# {n}");
            }
            print!("{}", snippet.body);
            Ok(())
        }
        Cmd::McpHeaders { token_file } => {
            let t = undenia_gateway::token_file::read_fresh_token_file(
                &token_file,
                undenia_gateway::util::now_secs(),
            )
            .map_err(|e| e.to_string())?;
            println!(
                "{}",
                undenia_gateway::token_file::authorization_header_json(&t)
            );
            Ok(())
        }
    }
}

async fn wait_for_signal() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        if let Ok(mut term) = signal(SignalKind::terminate()) {
            tokio::select! {
                _ = term.recv() => {}
                _ = tokio::signal::ctrl_c() => {}
            }
            return;
        }
    }
    let _ = tokio::signal::ctrl_c().await;
}
