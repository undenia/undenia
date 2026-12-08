// SPDX-License-Identifier: Apache-2.0

//! Periodic background work: retention, silent sensors, approval expiry,
//! session cleanup and optional anchoring.

use std::time::Duration;

use serde_json::json;
use sqlx::SqlitePool;

use crate::alerts::{self, Level};
use crate::config::Config;
use crate::ingest::Ingestor;
use crate::util::now_ms;

/// Result of one retention pass for one sensor.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Purge {
    /// Sensor.
    pub sensor: String,
    /// Events with `seq <= up_to_seq` were removed.
    pub up_to_seq: i64,
    /// Number of events removed.
    pub events: i64,
}

/// Purges events received before `cutoff_ms`, per sensor, only up to the
/// last checkpoint entirely before the cutoff, so that what remains starts
/// right after a signed checkpoint and stays verifiable. Every purge is
/// recorded in the append-only `purges` journal and in the audit log.
pub async fn purge_before(ingestor: &Ingestor, cutoff_ms: i64) -> Result<Vec<Purge>, sqlx::Error> {
    let pool = ingestor.pool();
    let sensors: Vec<(String,)> = sqlx::query_as("SELECT id FROM sensors ORDER BY id")
        .fetch_all(pool)
        .await?;
    let mut done = Vec::new();
    for (sid,) in sensors {
        let _guard = ingestor.write_lock().lock().await;
        // First event that must be kept, if any.
        let keep_from: Option<(i64,)> = sqlx::query_as(
            "SELECT MIN(seq) FROM events WHERE sensor = ? AND received_at >= ? HAVING COUNT(*) > 0",
        )
        .bind(&sid)
        .bind(cutoff_ms)
        .fetch_optional(pool)
        .await?;
        let limit = keep_from.map_or(i64::MAX, |(s,)| s);
        let cp: Option<(i64,)> = sqlx::query_as(
            "SELECT MAX(seq) FROM checkpoints WHERE sensor = ? AND seq < ? HAVING COUNT(*) > 0",
        )
        .bind(&sid)
        .bind(limit)
        .fetch_optional(pool)
        .await?;
        let Some((up_to,)) = cp else { continue };
        let mut conn = pool.acquire().await?;
        sqlx::query("BEGIN IMMEDIATE").execute(&mut *conn).await?;
        let r: Result<i64, sqlx::Error> = async {
            let (n,): (i64,) =
                sqlx::query_as("SELECT COUNT(*) FROM events WHERE sensor = ? AND seq <= ?")
                    .bind(&sid)
                    .bind(up_to)
                    .fetch_one(&mut *conn)
                    .await?;
            if n == 0 {
                return Ok(0);
            }
            sqlx::query("INSERT INTO purges (sensor, up_to_seq, events, cutoff_ms, created_at) VALUES (?, ?, ?, ?, ?)")
                .bind(&sid)
                .bind(up_to)
                .bind(n)
                .bind(cutoff_ms)
                .bind(now_ms())
                .execute(&mut *conn)
                .await?;
            sqlx::query("INSERT INTO purge_window (sensor, up_to_seq) VALUES (?, ?)")
                .bind(&sid)
                .bind(up_to)
                .execute(&mut *conn)
                .await?;
            sqlx::query("DELETE FROM events WHERE sensor = ? AND seq <= ?")
                .bind(&sid)
                .bind(up_to)
                .execute(&mut *conn)
                .await?;
            sqlx::query("DELETE FROM purge_window WHERE sensor = ?")
                .bind(&sid)
                .execute(&mut *conn)
                .await?;
            Ok(n)
        }
        .await;
        match r {
            Ok(n) => {
                sqlx::query("COMMIT").execute(&mut *conn).await?;
                if n > 0 {
                    crate::db::audit(
                        pool,
                        "system",
                        "retention.purge",
                        &sid,
                        json!({"up_to_seq": up_to, "events": n, "cutoff_ms": cutoff_ms}),
                    )
                    .await?;
                    tracing::info!(sensor = %sid, up_to_seq = up_to, events = n, "retention purge");
                    done.push(Purge {
                        sensor: sid,
                        up_to_seq: up_to,
                        events: n,
                    });
                }
            }
            Err(e) => {
                let _ = sqlx::query("ROLLBACK").execute(&mut *conn).await;
                return Err(e);
            }
        }
    }
    Ok(done)
}

/// Raises one alert per sensor that has been silent too long.
pub async fn check_silent_sensors(pool: &SqlitePool, minutes: u64) -> Result<(), sqlx::Error> {
    if minutes == 0 {
        return Ok(());
    }
    let cutoff = now_ms() - i64::try_from(minutes * 60_000).unwrap_or(i64::MAX);
    let rows: Vec<(String, Option<i64>)> = sqlx::query_as(
        "SELECT id, last_seen_at FROM sensors WHERE status = 'ok' AND silent_alerted = 0 \
         AND COALESCE(last_seen_at, enrolled_at) < ?",
    )
    .bind(cutoff)
    .fetch_all(pool)
    .await?;
    for (sid, last) in rows {
        alerts::raise(
            pool,
            alerts::integrity(
                "sensor_silent",
                "The sensor has stopped sending events",
                Level::High,
                &sid,
                None,
                json!({"last_seen_ms": last, "minutes": minutes}),
            ),
        )
        .await?;
        sqlx::query("UPDATE sensors SET silent_alerted = 1 WHERE id = ?")
            .bind(&sid)
            .execute(pool)
            .await?;
    }
    Ok(())
}

/// Marks pending approvals past their deadline as expired (denied).
pub async fn expire_approvals(pool: &SqlitePool) -> Result<u64, sqlx::Error> {
    let r = sqlx::query("UPDATE approvals SET status = 'expired', decided_at = ? WHERE status = 'pending' AND expires_at <= ?")
        .bind(now_ms())
        .bind(now_ms())
        .execute(pool)
        .await?;
    Ok(r.rows_affected())
}

/// Deletes expired sessions.
pub async fn clean_sessions(pool: &SqlitePool, idle_minutes: u64) -> Result<(), sqlx::Error> {
    let now = now_ms();
    let idle = i64::try_from(idle_minutes * 60_000).unwrap_or(i64::MAX);
    sqlx::query("DELETE FROM sessions WHERE expires_at <= ? OR last_seen <= ?")
        .bind(now)
        .bind(now - idle)
        .execute(pool)
        .await?;
    Ok(())
}

/// Starts every periodic task.
pub fn spawn_all(cfg: std::sync::Arc<Config>, ingestor: Ingestor) {
    let pool = ingestor.pool().clone();
    {
        let (pool, cfg) = (pool.clone(), cfg.clone());
        tokio::spawn(async move {
            let mut t = tokio::time::interval(Duration::from_secs(30));
            loop {
                t.tick().await;
                if let Err(e) = expire_approvals(&pool).await {
                    tracing::error!(error = %e, "approval expiry failed");
                }
                if let Err(e) = check_silent_sensors(&pool, cfg.alerts.sensor_silence_minutes).await
                {
                    tracing::error!(error = %e, "silent sensor check failed");
                }
                if let Err(e) = clean_sessions(&pool, cfg.auth.session_idle_minutes).await {
                    tracing::error!(error = %e, "session cleanup failed");
                }
            }
        });
    }
    if cfg.retention.days > 0 {
        let (ing, days) = (ingestor.clone(), cfg.retention.days);
        tokio::spawn(async move {
            let mut t = tokio::time::interval(Duration::from_secs(3600));
            loop {
                t.tick().await;
                let cutoff = now_ms() - i64::try_from(days * 86_400_000).unwrap_or(i64::MAX);
                if let Err(e) = purge_before(&ing, cutoff).await {
                    tracing::error!(error = %e, "retention purge failed");
                }
            }
        });
    }
    if cfg.anchoring.enabled {
        let (pool, cfg) = (pool, cfg.clone());
        tokio::spawn(async move {
            let mut t =
                tokio::time::interval(Duration::from_secs(cfg.anchoring.interval_minutes * 60));
            t.tick().await;
            loop {
                t.tick().await;
                if let Err(e) = crate::anchor::anchor_once(&pool, &cfg.anchoring).await {
                    tracing::warn!(error = %e, "anchoring failed; will retry");
                    let _ = alerts::raise(
                        &pool,
                        alerts::NewAlert {
                            sensor: None,
                            ..alerts::integrity(
                                "anchor_failed",
                                "Anchoring failed",
                                Level::Low,
                                "",
                                None,
                                json!({}),
                            )
                        },
                    )
                    .await;
                }
            }
        });
    }
}
