// SPDX-License-Identifier: Apache-2.0

//! Verifiable exports (SPEC §7) and server-side verification.
//!
//! An export is JSON Lines: for each sensor, the checkpoint just before the
//! first retained event (when older events were purged), then every event in
//! `seq` order, each checkpoint right after the event it signs. It is checked
//! offline with `undenia-verify --keys keys.json export.jsonl`.

use std::collections::BTreeMap;

use serde_json::{json, Value};
use sqlx::SqlitePool;
use tokio::sync::mpsc;
use undenia_format::{KeyValidity, PublicKey, Report, TrustedKeys, Uuid7, Verifier, VerifyOptions};

/// Rows read per query.
const PAGE: i64 = 1000;

/// Streams the export of one sensor, or of all sensors, as lines (each
/// without its `\n`). Stops quietly if the receiver goes away.
pub async fn export_lines(
    pool: &SqlitePool,
    sensor: Option<&str>,
    tx: &mpsc::Sender<Vec<u8>>,
) -> Result<(), sqlx::Error> {
    let sensors: Vec<(String,)> = match sensor {
        Some(s) => {
            sqlx::query_as("SELECT id FROM sensors WHERE id = ?")
                .bind(s)
                .fetch_all(pool)
                .await?
        }
        None => {
            sqlx::query_as("SELECT id FROM sensors ORDER BY id")
                .fetch_all(pool)
                .await?
        }
    };
    for (sid,) in sensors {
        let min: Option<(i64,)> =
            sqlx::query_as("SELECT MIN(seq) FROM events WHERE sensor = ? HAVING COUNT(*) > 0")
                .bind(&sid)
                .fetch_optional(pool)
                .await?;
        let Some((min,)) = min else { continue };
        let cps: Vec<(i64, Vec<u8>)> = sqlx::query_as(
            "SELECT seq, jcs FROM checkpoints WHERE sensor = ? AND seq >= ? ORDER BY seq",
        )
        .bind(&sid)
        .bind(min - 1)
        .fetch_all(pool)
        .await?;
        let mut cps: BTreeMap<i64, Vec<u8>> = cps.into_iter().collect();
        if let Some(anchor) = cps.remove(&(min - 1)) {
            if tx.send(anchor).await.is_err() {
                return Ok(());
            }
        }
        let mut after = min - 1;
        loop {
            let rows: Vec<(i64, Vec<u8>)> = sqlx::query_as(
                "SELECT seq, jcs FROM events WHERE sensor = ? AND seq > ? ORDER BY seq LIMIT ?",
            )
            .bind(&sid)
            .bind(after)
            .bind(PAGE)
            .fetch_all(pool)
            .await?;
            let Some((last, _)) = rows.last() else { break };
            after = *last;
            for (seq, jcs) in rows {
                if tx.send(jcs).await.is_err() {
                    return Ok(());
                }
                if let Some(cp) = cps.remove(&seq) {
                    if tx.send(cp).await.is_err() {
                        return Ok(());
                    }
                }
            }
        }
    }
    Ok(())
}

/// Registered public keys of every sensor, in the verifier's keys format
/// (version 2): each key may sign from the position it was registered at
/// until the position before the next key of that sensor, so that a retired
/// key is refused even where an export does not show the rotation.
pub async fn trusted_keys(pool: &SqlitePool) -> Result<TrustedKeys, sqlx::Error> {
    let rows: Vec<(String, String, i64)> = sqlx::query_as(
        "SELECT sensor, key, from_seq FROM sensor_keys ORDER BY sensor, from_seq, added_at",
    )
    .fetch_all(pool)
    .await?;
    Ok(keys_with_periods(rows))
}

/// Builds validity periods from `(sensor, key, from_seq)` rows sorted by
/// sensor then `from_seq`.
fn keys_with_periods(rows: Vec<(String, String, i64)>) -> TrustedKeys {
    let mut keys = TrustedKeys::new();
    let parsed: Vec<(Uuid7, PublicKey, u64)> = rows
        .into_iter()
        .filter_map(|(s, k, from)| {
            Some((
                Uuid7::parse(&s, "sensor").ok()?,
                PublicKey::from_b64(&k).ok()?,
                u64::try_from(from).ok()?,
            ))
        })
        .collect();
    for (i, (s, k, from)) in parsed.iter().enumerate() {
        let until = parsed
            .get(i + 1)
            .filter(|(next_s, _, next_from)| next_s == s && next_from > from)
            .map(|(_, _, next_from)| next_from - 1);
        keys.insert_range(
            *s,
            *k,
            KeyValidity {
                from_seq: *from,
                until_seq: until,
            },
        );
    }
    keys
}

/// Anchoring proofs, one JSON object per line (`anchors.jsonl`).
pub async fn anchor_lines(pool: &SqlitePool) -> Result<Vec<String>, sqlx::Error> {
    let rows: Vec<(i64, i64, String, String, String, String, String)> = sqlx::query_as(
        "SELECT id, created_at, method, root, leaves, calendar, proof FROM anchors ORDER BY id",
    )
    .fetch_all(pool)
    .await?;
    Ok(rows
        .into_iter()
        .map(|(id, at, method, root, leaves, calendar, proof)| {
            let leaves: Value = serde_json::from_str(&leaves).unwrap_or(Value::Null);
            json!({
                "type": "anchor",
                "id": id,
                "created_at_ms": at,
                "method": method,
                "root": root,
                "leaf_domain": "undenia/v1/anchor-leaf",
                "checkpoints": leaves,
                "calendar": calendar,
                "ots": proof,
            })
            .to_string()
        })
        .collect())
}

/// Verifies what is stored, exactly as an offline verifier would verify an
/// export, against the registered keys.
pub async fn verify_stored(pool: &SqlitePool, sensor: Option<&str>) -> Result<Report, sqlx::Error> {
    let keys = trusted_keys(pool).await?;
    let (tx, mut rx) = mpsc::channel::<Vec<u8>>(1024);
    let consumer = tokio::task::spawn_blocking(move || {
        let mut v = Verifier::new(VerifyOptions {
            trusted_keys: Some(keys),
            ..VerifyOptions::default()
        });
        let mut n = 0u64;
        while let Some(line) = rx.blocking_recv() {
            n += 1;
            if v.push_line(n, &line).is_err() {
                break;
            }
        }
        v.finish()
    });
    let produced = export_lines(pool, sensor, &tx).await;
    drop(tx);
    let report = consumer
        .await
        .map_err(|e| sqlx::Error::Protocol(format!("verification task failed: {e}")))?;
    produced?;
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keys_get_periods_from_rotations() {
        let s = "01a2514e-f9e0-704c-ab7d-180c186fef05".to_owned();
        let t = "01a2514e-f9e0-7dcb-a4e0-16d395f0719e".to_owned();
        let k = |b: u8| {
            PublicKey::from(
                &undenia_format::ed25519_dalek::SigningKey::from_bytes(&[b; 32]).verifying_key(),
            )
        };
        let keys = keys_with_periods(vec![
            (s.clone(), k(1).to_b64(), 0),
            (s.clone(), k(2).to_b64(), 5),
            (s.clone(), k(3).to_b64(), 9),
            (t.clone(), k(4).to_b64(), 0),
        ]);
        let (s, t) = (
            Uuid7::parse(&s, "s").unwrap(),
            Uuid7::parse(&t, "t").unwrap(),
        );
        assert!(keys.allows(&s, &k(1), 4) && !keys.allows(&s, &k(1), 5));
        assert!(keys.allows(&s, &k(2), 5) && keys.allows(&s, &k(2), 8));
        assert!(!keys.allows(&s, &k(2), 9));
        assert!(keys.allows(&s, &k(3), 1 << 40));
        assert!(keys.allows(&t, &k(4), 1 << 40));
        assert!(!keys.is_legacy());
        assert!(keys.to_json().contains(r#""v":2"#));
    }
}
