// SPDX-License-Identifier: Apache-2.0

//! Assembly of the server: state, routers, listeners and background tasks.

use std::sync::Arc;
use std::time::Duration;

use axum::http::header::CACHE_CONTROL;
use axum::http::{HeaderValue, StatusCode};
use axum::Router;
use sqlx::SqlitePool;
use thiserror::Error;
use tokio::net::TcpListener;
use tokio::sync::{mpsc, watch};
use tower_http::set_header::SetResponseHeaderLayer;
use tower_http::timeout::TimeoutLayer;

use crate::config::{ClientAuth, Config};
use crate::detection::{self, Detector};
use crate::ingest::Ingestor;
use crate::rules::RuleSet;
use crate::state::{AppState, LoginLimiter};
use crate::tls::{self, SensorCa, ServerIdentity};

/// A start-up failure.
#[derive(Debug, Error)]
pub enum StartError {
    /// Database.
    #[error("database: {0}")]
    Db(#[from] sqlx::Error),
    /// Migrations.
    #[error("database migration: {0}")]
    Migrate(#[from] sqlx::migrate::MigrateError),
    /// TLS material.
    #[error("TLS: {0}")]
    Tls(#[from] tls::TlsError),
    /// Listener.
    #[error("cannot listen on {addr}: {source}")]
    Listen {
        /// Address.
        addr: std::net::SocketAddr,
        /// Cause.
        source: std::io::Error,
    },
    /// Data directory.
    #[error("data directory: {0}")]
    DataDir(String),
}

/// Builds the shared state and starts the detection task.
pub fn build_state(
    cfg: Arc<Config>,
    pool: SqlitePool,
    identity: Option<&ServerIdentity>,
    sensor_ca: Option<Arc<SensorCa>>,
) -> AppState {
    let rules = Arc::new(match &cfg.rules.dir {
        Some(dir) => {
            let set = RuleSet::load(dir);
            tracing::info!(rules = set.rules.len(), errors = set.errors.len(), dir = %dir.display(), "detection rules loaded");
            for e in &set.errors {
                tracing::warn!(file = %e.file, error = %e.error, "rule not loaded");
            }
            set
        }
        None => RuleSet::default(),
    });
    let (tx, rx) = mpsc::channel(64);
    let detector = Detector::new(rules.clone(), cfg.rules_context());
    tokio::spawn(detection::run(pool.clone(), detector, rx));
    let approval_ms = i64::try_from(cfg.approvals.timeout_minutes * 60_000).unwrap_or(i64::MAX);
    let ingestor = Ingestor::new(
        pool.clone(),
        Some(tx),
        cfg.ingest.max_batch_items,
        approval_ms,
    );
    AppState {
        limiter: Arc::new(LoginLimiter::new(cfg.auth.max_failed_logins)),
        setup_token_path: cfg.data_dir.join("setup-token"),
        server_cert_fingerprint: identity.map(|i| i.fingerprint.clone()),
        cfg,
        pool,
        ingestor,
        rules,
        sensor_ca,
    }
}

/// The web interface and REST API.
pub fn http_router(state: AppState, tls: bool) -> Router {
    let timeout = Duration::from_secs(state.cfg.http.request_timeout_secs);
    let api = crate::api::router(&state).layer(SetResponseHeaderLayer::overriding(
        CACHE_CONTROL,
        HeaderValue::from_static("no-store"),
    ));
    let mut app =
        api.fallback(crate::web::fallback)
            .with_state(state)
            .layer(TimeoutLayer::with_status_code(
                StatusCode::REQUEST_TIMEOUT,
                timeout,
            ));
    for (name, value) in crate::web::security_headers(tls) {
        app = app.layer(SetResponseHeaderLayer::overriding(name, value));
    }
    app
}

/// The gRPC ingestion endpoint.
pub fn grpc_router(state: AppState) -> Router {
    Router::new().route_service("/undenia.v1.Ingest/{*method}", crate::grpc::service(state))
}

/// Creates the first-run setup token when no account exists yet.
async fn prepare_setup(state: &AppState) -> Result<(), StartError> {
    let (n,): (i64,) = sqlx::query_as("SELECT COUNT(*) FROM users")
        .fetch_one(&state.pool)
        .await?;
    let path = &state.setup_token_path;
    if n > 0 {
        let _ = std::fs::remove_file(path);
        return Ok(());
    }
    let _ = std::fs::remove_file(path);
    let token = crate::util::new_secret("").map_err(|e| StartError::DataDir(e.to_string()))?;
    tls::write_private(path, token.as_bytes())?;
    tracing::warn!(
        path = %path.display(),
        "no account yet: open the web interface and enter the setup token stored in this file \
         (or run `undenia-server user add --admin <name>`)"
    );
    Ok(())
}

/// Runs the server until SIGINT or SIGTERM.
pub async fn run(cfg: Config) -> Result<(), StartError> {
    let cfg = Arc::new(cfg);
    tls::create_private_dir(&cfg.data_dir)?;
    let pool = crate::db::open(&cfg.database_path()).await?;
    let identity = tls::server_identity(&cfg)?;
    let mtls = identity.is_some() && cfg.grpc.enabled && cfg.grpc.client_auth != ClientAuth::Off;
    let sensor_ca = if mtls {
        Some(Arc::new(SensorCa::load_or_create(&cfg)?))
    } else {
        None
    };
    let state = build_state(cfg.clone(), pool, identity.as_ref(), sensor_ca.clone());
    prepare_setup(&state).await?;
    crate::tasks::spawn_all(cfg.clone(), state.ingestor.clone());

    let (stop_tx, stop_rx) = watch::channel(false);
    let mut servers = Vec::new();

    let http_tls = identity
        .as_ref()
        .map(|id| tls::server_config(id, None))
        .transpose()?;
    let listener =
        TcpListener::bind(cfg.http.listen)
            .await
            .map_err(|source| StartError::Listen {
                addr: cfg.http.listen,
                source,
            })?;
    tracing::info!(addr = %cfg.http.listen, tls = http_tls.is_some(), "web interface and API listening");
    if let Some(id) = &identity {
        tracing::info!(sha256 = %id.fingerprint, "server certificate");
    }
    servers.push(tokio::spawn(crate::net::serve(
        listener,
        http_tls.clone(),
        http_router(state.clone(), http_tls.is_some()),
        stop_rx.clone(),
    )));

    if cfg.grpc.enabled {
        let grpc_tls = identity
            .as_ref()
            .map(|id| {
                tls::server_config(
                    id,
                    sensor_ca.as_deref().map(|ca| (ca, cfg.grpc.client_auth)),
                )
            })
            .transpose()?;
        let listener =
            TcpListener::bind(cfg.grpc.listen)
                .await
                .map_err(|source| StartError::Listen {
                    addr: cfg.grpc.listen,
                    source,
                })?;
        tracing::info!(addr = %cfg.grpc.listen, tls = grpc_tls.is_some(), client_auth = ?cfg.grpc.client_auth, "gRPC ingestion listening");
        servers.push(tokio::spawn(crate::net::serve(
            listener,
            grpc_tls,
            grpc_router(state.clone()),
            stop_rx,
        )));
    }

    shutdown_signal().await;
    tracing::info!("shutting down");
    let _ = stop_tx.send(true);
    for s in servers {
        let _ = tokio::time::timeout(Duration::from_secs(5), s).await;
    }
    state.pool.close().await;
    Ok(())
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let term = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut s) => {
                s.recv().await;
            }
            Err(_) => std::future::pending::<()>().await,
        }
    };
    #[cfg(not(unix))]
    let term = std::future::pending::<()>();
    tokio::select! {
        _ = ctrl_c => {},
        _ = term => {},
    }
}
