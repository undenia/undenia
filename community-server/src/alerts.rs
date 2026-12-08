// SPDX-License-Identifier: Apache-2.0

//! Alerts: raised by detection rules and by integrity checks.

use serde::Serialize;
use serde_json::{json, Value};
use sqlx::SqlitePool;
use utoipa::ToSchema;

use crate::util::{now_ms, truncate};

/// Alert severity, as in the rule format.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, ToSchema)]
#[serde(rename_all = "snake_case")]
pub enum Level {
    /// For information only.
    Informational,
    /// Low.
    Low,
    /// Medium.
    Medium,
    /// High.
    High,
    /// Critical.
    Critical,
}

impl Level {
    /// The stored name.
    pub fn as_str(self) -> &'static str {
        match self {
            Level::Informational => "informational",
            Level::Low => "low",
            Level::Medium => "medium",
            Level::High => "high",
            Level::Critical => "critical",
        }
    }

    /// Parses a stored or rule level.
    pub fn parse(s: &str) -> Option<Self> {
        Some(match s {
            "informational" => Level::Informational,
            "low" => Level::Low,
            "medium" => Level::Medium,
            "high" => Level::High,
            "critical" => Level::Critical,
            _ => return None,
        })
    }
}

/// A new alert.
#[derive(Clone, Debug)]
pub struct NewAlert {
    /// `rule` or `integrity`.
    pub source: &'static str,
    /// Rule id, or integrity code (e.g. `chain_broken`).
    pub code: String,
    /// Short title.
    pub title: String,
    /// Severity.
    pub level: Level,
    /// Sensor concerned.
    pub sensor: Option<String>,
    /// Event concerned.
    pub seq: Option<u64>,
    /// Agent concerned.
    pub agent_id: Option<String>,
    /// Extra JSON details (bounded).
    pub details: Value,
}

/// Longest stored `details`, in bytes.
const MAX_DETAILS: usize = 16 << 10;

/// Stores an alert. Integrity alerts with the same code and sensor are
/// merged into the open alert (its `details.repeats` is incremented) so that
/// a misbehaving sensor cannot flood the queue.
pub async fn raise(pool: &SqlitePool, a: NewAlert) -> Result<i64, sqlx::Error> {
    let now = now_ms();
    if a.source == "integrity" {
        let open: Option<(i64, String)> = sqlx::query_as(
            "SELECT id, details FROM alerts WHERE source = 'integrity' AND code = ? AND sensor IS ? \
             AND status = 'open' ORDER BY id DESC LIMIT 1",
        )
        .bind(&a.code)
        .bind(&a.sensor)
        .fetch_optional(pool)
        .await?;
        if let Some((id, details)) = open {
            let mut d: Value = serde_json::from_str(&details).unwrap_or_else(|_| json!({}));
            let repeats = d.get("repeats").and_then(Value::as_u64).unwrap_or(1) + 1;
            if let Some(obj) = d.as_object_mut() {
                obj.insert("repeats".into(), json!(repeats));
                obj.insert("last_seq".into(), json!(a.seq));
            }
            sqlx::query("UPDATE alerts SET details = ?, updated_at = ? WHERE id = ?")
                .bind(d.to_string())
                .bind(now)
                .bind(id)
                .execute(pool)
                .await?;
            return Ok(id);
        }
    }
    let mut details = a.details.to_string();
    if details.len() > MAX_DETAILS {
        details = json!({"truncated": true}).to_string();
    }
    let id: (i64,) = sqlx::query_as(
        "INSERT INTO alerts (created_at, source, code, title, level, sensor, seq, agent_id, details, updated_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
    )
    .bind(now)
    .bind(a.source)
    .bind(truncate(&a.code, 128))
    .bind(truncate(&a.title, 300))
    .bind(a.level.as_str())
    .bind(&a.sensor)
    .bind(a.seq.and_then(|s| i64::try_from(s).ok()))
    .bind(a.agent_id.as_deref().map(|s| truncate(s, 256)))
    .bind(details)
    .bind(now)
    .fetch_one(pool)
    .await?;
    tracing::warn!(
        alert = id.0,
        source = a.source,
        code = %a.code,
        level = a.level.as_str(),
        sensor = a.sensor.as_deref().unwrap_or(""),
        "alert raised"
    );
    Ok(id.0)
}

/// An integrity alert about a sensor.
pub fn integrity(
    code: &str,
    title: &str,
    level: Level,
    sensor: &str,
    seq: Option<u64>,
    details: Value,
) -> NewAlert {
    NewAlert {
        source: "integrity",
        code: code.to_string(),
        title: title.to_string(),
        level,
        sensor: Some(sensor.to_string()),
        seq,
        agent_id: None,
        details,
    }
}
