// SPDX-License-Identifier: Apache-2.0

//! Optional, free anchoring of checkpoints in Bitcoin through public
//! OpenTimestamps calendars (SPEC §8). Disabled by default.
//!
//! Every interval, the checkpoints not yet anchored are grouped in an RFC 6962
//! Merkle tree (leaves: `undenia/v1/anchor-leaf` hashes of the checkpoints).
//! Only the 32-byte root is sent to the calendars. Each calendar returns a
//! pending timestamp, stored as a standard `.ots` file whose digest is the
//! root; `ots upgrade` completes it once the calendar's Bitcoin transaction
//! is confirmed (a few hours later). Proofs are exported in `anchors.jsonl`.

#[cfg(feature = "opentimestamps")]
use serde_json::json;
use sqlx::SqlitePool;
#[cfg(feature = "opentimestamps")]
use undenia_format::{merkle, Checkpoint};

use crate::config::AnchoringConfig;
#[cfg(feature = "opentimestamps")]
use crate::util::{b64, now_ms};

/// Magic bytes of a detached OpenTimestamps proof file.
pub const OTS_MAGIC: &[u8] = b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94";
/// Most checkpoints in one anchor.
#[cfg(feature = "opentimestamps")]
const MAX_LEAVES: i64 = 100_000;
/// Largest calendar response accepted.
#[cfg(feature = "opentimestamps")]
const MAX_RESPONSE: usize = 64 << 10;

/// Builds a `.ots` file from a calendar response for `digest`.
pub fn ots_file(digest: &[u8; 32], calendar_response: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(OTS_MAGIC.len() + 34 + calendar_response.len());
    out.extend_from_slice(OTS_MAGIC);
    out.push(0x01); // major version
    out.push(0x08); // file hash operation: SHA-256
    out.extend_from_slice(digest);
    out.extend_from_slice(calendar_response);
    out
}

/// Anchors pending checkpoints once. Returns the number of checkpoints
/// anchored.
#[cfg(feature = "opentimestamps")]
pub async fn anchor_once(pool: &SqlitePool, cfg: &AnchoringConfig) -> Result<usize, String> {
    let rows: Vec<(String, i64, Vec<u8>)> = sqlx::query_as(
        "SELECT sensor, seq, jcs FROM checkpoints WHERE anchored = 0 ORDER BY sensor, seq LIMIT ?",
    )
    .bind(MAX_LEAVES)
    .fetch_all(pool)
    .await
    .map_err(|e| e.to_string())?;
    if rows.is_empty() {
        return Ok(0);
    }
    let mut cps = Vec::with_capacity(rows.len());
    for (_, _, jcs) in &rows {
        cps.push(Checkpoint::parse(jcs).map_err(|e| e.to_string())?);
    }
    let root = merkle::anchor_root(&cps);
    let leaves = json!(rows
        .iter()
        .map(|(s, q, _)| json!({"sensor": s, "seq": q}))
        .collect::<Vec<_>>());
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(30))
        .https_only(true)
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("undenia-server")
        .build()
        .map_err(|e| e.to_string())?;
    let mut stored = 0;
    for cal in &cfg.calendars {
        let url = format!("{}/digest", cal.trim_end_matches('/'));
        let resp = client
            .post(&url)
            .header("Accept", "application/vnd.opentimestamps.v1")
            .body(root.as_bytes().to_vec())
            .send()
            .await;
        let body = match resp {
            Ok(r) if r.status().is_success() => match r.bytes().await {
                Ok(b) if !b.is_empty() && b.len() <= MAX_RESPONSE => b,
                _ => {
                    tracing::warn!(calendar = %cal, "invalid calendar response");
                    continue;
                }
            },
            Ok(r) => {
                tracing::warn!(calendar = %cal, status = %r.status(), "calendar refused the digest");
                continue;
            }
            Err(e) => {
                tracing::warn!(calendar = %cal, error = %e, "calendar unreachable");
                continue;
            }
        };
        let proof = ots_file(root.as_bytes(), &body);
        sqlx::query(
            "INSERT INTO anchors (created_at, method, root, leaves, calendar, proof) VALUES (?, 'opentimestamps', ?, ?, ?, ?)",
        )
        .bind(now_ms())
        .bind(root.to_b64())
        .bind(leaves.to_string())
        .bind(cal)
        .bind(b64(&proof))
        .execute(pool)
        .await
        .map_err(|e| e.to_string())?;
        stored += 1;
    }
    if stored == 0 {
        return Err("no calendar accepted the digest".into());
    }
    for (s, q, _) in &rows {
        sqlx::query("UPDATE checkpoints SET anchored = 1 WHERE sensor = ? AND seq = ?")
            .bind(s)
            .bind(q)
            .execute(pool)
            .await
            .map_err(|e| e.to_string())?;
    }
    tracing::info!(checkpoints = rows.len(), calendars = stored, root = %root.to_b64(), "checkpoints anchored");
    Ok(rows.len())
}

/// Without the `opentimestamps` feature, anchoring is unavailable.
#[cfg(not(feature = "opentimestamps"))]
pub async fn anchor_once(_pool: &SqlitePool, _cfg: &AnchoringConfig) -> Result<usize, String> {
    Err("this build has no OpenTimestamps support".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ots_file_layout() {
        let f = ots_file(&[7u8; 32], &[0xf0, 0x01]);
        assert!(f.starts_with(OTS_MAGIC));
        assert_eq!(f[OTS_MAGIC.len()], 1);
        assert_eq!(f[OTS_MAGIC.len() + 1], 0x08);
        assert_eq!(&f[OTS_MAGIC.len() + 2..OTS_MAGIC.len() + 34], &[7u8; 32]);
        assert_eq!(&f[OTS_MAGIC.len() + 34..], &[0xf0, 0x01]);
    }
}
