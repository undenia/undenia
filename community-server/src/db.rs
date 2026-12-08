// SPDX-License-Identifier: Apache-2.0

//! SQLite database: connection pool, pragmas and embedded migrations.

use std::path::Path;
use std::str::FromStr;
use std::time::Duration;

use sqlx::sqlite::{SqliteConnectOptions, SqliteJournalMode, SqlitePoolOptions, SqliteSynchronous};
use sqlx::SqlitePool;

/// Migrations embedded in the binary.
pub static MIGRATOR: sqlx::migrate::Migrator = sqlx::migrate!("./migrations");

/// Opens (and creates if needed) the database at `path` and applies migrations.
pub async fn open(path: &Path) -> Result<SqlitePool, sqlx::Error> {
    let opts = SqliteConnectOptions::new()
        .filename(path)
        .create_if_missing(true);
    open_with(opts).await
}

/// An in-memory database, for tests.
pub async fn open_memory() -> Result<SqlitePool, sqlx::Error> {
    let opts = SqliteConnectOptions::from_str("sqlite::memory:")?;
    // One connection: every connection to ":memory:" is a separate database.
    let pool = SqlitePoolOptions::new()
        .max_connections(1)
        .connect_with(pragmas(opts))
        .await?;
    MIGRATOR.run(&pool).await?;
    Ok(pool)
}

fn pragmas(opts: SqliteConnectOptions) -> SqliteConnectOptions {
    opts.journal_mode(SqliteJournalMode::Wal)
        // Evidence must survive a power loss once acknowledged.
        .synchronous(SqliteSynchronous::Full)
        .foreign_keys(true)
        .busy_timeout(Duration::from_secs(10))
        .pragma("trusted_schema", "OFF")
        .pragma("secure_delete", "ON")
}

async fn open_with(opts: SqliteConnectOptions) -> Result<SqlitePool, sqlx::Error> {
    let pool = SqlitePoolOptions::new()
        .max_connections(8)
        .acquire_timeout(Duration::from_secs(15))
        .connect_with(pragmas(opts))
        .await?;
    MIGRATOR.run(&pool).await?;
    Ok(pool)
}

/// Writes a consistent copy of the database to `dest` (`VACUUM INTO`), safe
/// while the server is running.
pub async fn backup(pool: &SqlitePool, dest: &Path) -> Result<(), sqlx::Error> {
    let dest = dest
        .to_str()
        .ok_or_else(|| sqlx::Error::Protocol("backup path is not valid UTF-8".into()))?;
    sqlx::query("VACUUM INTO ?")
        .bind(dest)
        .execute(pool)
        .await?;
    Ok(())
}

/// Records a security-relevant action in the append-only audit log.
pub async fn audit(
    pool: &SqlitePool,
    actor: &str,
    action: &str,
    target: &str,
    details: serde_json::Value,
) -> Result<(), sqlx::Error> {
    sqlx::query(
        "INSERT INTO audit_log (at, actor, action, target, details) VALUES (?, ?, ?, ?, ?)",
    )
    .bind(crate::util::now_ms())
    .bind(actor)
    .bind(action)
    .bind(target)
    .bind(details.to_string())
    .execute(pool)
    .await?;
    Ok(())
}
