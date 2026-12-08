// SPDX-License-Identifier: Apache-2.0

//! Verification and storage of incoming batches.
//!
//! Every batch is checked against the sensor's stored chain before anything
//! is written (SPEC §4, §5):
//!
//! - each line is parsed strictly and must already be in canonical (JCS) form,
//!   so that the stored bytes are exactly the hashed bytes;
//! - new events must continue the stored chain without gap (`seq`, `prev`);
//! - an event resent with a known `seq` must be byte-identical to the stored
//!   one, otherwise the chain was forked;
//! - checkpoints must be signed by the key in force at their `seq`, match the
//!   stored or incoming event hash at that `seq`, and never go backwards;
//! - key rotations must be signed by the key they replace.
//!
//! A batch that fails any check is rejected as a whole and raises an
//! integrity alert. Nothing is ever updated or deleted: the tables are
//! append-only (see the migrations).

use std::collections::HashMap;
use std::sync::Arc;

use serde_json::{json, Value};
use sqlx::{SqliteConnection, SqlitePool};
use thiserror::Error;
use tokio::sync::{mpsc, Mutex};
use undenia_format::{
    verify_segment, ChainError, Checkpoint, Event, Hash256, KeyRotation, Kind, PublicKey, Uuid7,
};

use crate::alerts::{self, Level};
use crate::util::{now_ms, truncate};

/// Why a batch was refused.
#[derive(Debug, Error)]
pub enum IngestError {
    /// The caller is not an enrolled, active sensor.
    #[error("sensor is not enrolled or not active")]
    Unauthorized,
    /// The batch is malformed (not a tampering signal).
    #[error("malformed batch: {0}")]
    Malformed(String),
    /// The batch does not continue the stored chain; resend from `expected`.
    #[error("batch starts at seq {found}, expected {expected}")]
    Gap {
        /// Next seq the server expects.
        expected: u64,
        /// First new seq received.
        found: u64,
    },
    /// The batch contradicts the stored evidence.
    #[error("rejected: {code}: {message}")]
    Tampered {
        /// Stable code (same names as the verifier's findings).
        code: &'static str,
        /// Explanation, safe to return to the sensor.
        message: String,
    },
    /// Too many items.
    #[error("batch too large")]
    TooLarge,
    /// Storage failure.
    #[error("storage error")]
    Db(#[from] sqlx::Error),
}

/// Result of an accepted batch.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Outcome {
    /// Highest seq durably stored for the sensor (`None` if no event yet).
    pub stored_seq: Option<u64>,
    /// New events stored.
    pub stored_events: u64,
    /// Events already stored (identical retransmissions).
    pub duplicates: u64,
    /// New checkpoints stored.
    pub stored_checkpoints: u64,
}

/// An event accepted and stored, handed to detection.
#[derive(Clone, Debug)]
pub struct Accepted {
    /// The event.
    pub event: Event,
}

/// Shared ingestion service.
#[derive(Clone)]
pub struct Ingestor {
    pool: SqlitePool,
    /// SQLite has one writer: evidence writes are serialized here.
    write_lock: Arc<Mutex<()>>,
    detection: Option<mpsc::Sender<Vec<Accepted>>>,
    max_items: usize,
    approval_timeout_ms: i64,
}

struct SensorRow {
    status: String,
    next_seq: u64,
    head: Hash256,
    last_cp_seq: Option<u64>,
    last_cp_head: Option<Hash256>,
}

fn to_i64(v: u64) -> i64 {
    // seq values are bounded by 2^53 - 1 (SPEC §3).
    i64::try_from(v).unwrap_or(i64::MAX)
}

fn hash_from_b64(s: &str) -> Result<Hash256, IngestError> {
    Hash256::from_b64(s).map_err(|_| IngestError::Malformed("corrupt stored hash".into()))
}

impl Ingestor {
    /// A new ingestor. Accepted events are sent to `detection`, if any.
    pub fn new(
        pool: SqlitePool,
        detection: Option<mpsc::Sender<Vec<Accepted>>>,
        max_items: usize,
        approval_timeout_ms: i64,
    ) -> Self {
        Self {
            pool,
            write_lock: Arc::new(Mutex::new(())),
            detection,
            max_items,
            approval_timeout_ms,
        }
    }

    /// The database pool.
    pub fn pool(&self) -> &SqlitePool {
        &self.pool
    }

    /// The lock serializing evidence writes.
    pub(crate) fn write_lock(&self) -> &Arc<Mutex<()>> {
        &self.write_lock
    }

    /// Verifies and stores one batch for the authenticated `sensor`.
    ///
    /// `events` and `checkpoints` are canonical JSON lines (SPEC §9).
    pub async fn ingest(
        &self,
        sensor: Uuid7,
        events: &[Vec<u8>],
        checkpoints: &[Vec<u8>],
    ) -> Result<Outcome, IngestError> {
        if events.len() + checkpoints.len() > self.max_items {
            return Err(IngestError::TooLarge);
        }
        let parsed_events = parse_events(sensor, events)?;
        let parsed_cps = parse_checkpoints(sensor, checkpoints)?;

        let guard = self.write_lock.lock().await;
        let mut conn = self.pool.acquire().await?;
        sqlx::query("BEGIN IMMEDIATE").execute(&mut *conn).await?;
        let result = self
            .apply(&mut conn, sensor, &parsed_events, &parsed_cps)
            .await;
        match result {
            Ok((outcome, accepted)) => {
                if let Err(e) = sqlx::query("COMMIT").execute(&mut *conn).await {
                    let _ = sqlx::query("ROLLBACK").execute(&mut *conn).await;
                    return Err(e.into());
                }
                drop(conn);
                drop(guard);
                if let (Some(tx), false) = (&self.detection, accepted.is_empty()) {
                    // Back-pressure: ingestion waits for detection to keep up.
                    let _ = tx.send(accepted).await;
                }
                Ok(outcome)
            }
            Err(err) => {
                let _ = sqlx::query("ROLLBACK").execute(&mut *conn).await;
                drop(conn);
                drop(guard);
                self.report_rejection(sensor, &err).await;
                Err(err)
            }
        }
    }

    async fn report_rejection(&self, sensor: Uuid7, err: &IngestError) {
        let alert = match err {
            IngestError::Tampered { code, message } => Some(alerts::integrity(
                code,
                "Batch rejected: it contradicts the stored evidence",
                Level::Critical,
                &sensor.to_string(),
                None,
                json!({"message": truncate(message, 500)}),
            )),
            IngestError::Gap { expected, found } => Some(alerts::integrity(
                "sequence_gap",
                "Batch rejected: events are missing before it",
                Level::Medium,
                &sensor.to_string(),
                Some(*found),
                json!({"expected": expected, "found": found}),
            )),
            _ => None,
        };
        tracing::warn!(sensor = %sensor, error = %err, "batch rejected");
        if let Some(a) = alert {
            if let Err(e) = alerts::raise(&self.pool, a).await {
                tracing::error!(error = %e, "cannot store alert");
            }
        }
    }

    async fn load_sensor(
        conn: &mut SqliteConnection,
        sensor: &str,
    ) -> Result<SensorRow, IngestError> {
        type Row = (String, i64, String, Option<i64>, Option<String>);
        let row: Option<Row> = sqlx::query_as(
            "SELECT status, next_seq, head, last_cp_seq, last_cp_head FROM sensors WHERE id = ?",
        )
        .bind(sensor)
        .fetch_optional(&mut *conn)
        .await?;
        let (status, next_seq, head, last_cp_seq, last_cp_head) =
            row.ok_or(IngestError::Unauthorized)?;
        Ok(SensorRow {
            status,
            next_seq: u64::try_from(next_seq).unwrap_or(0),
            head: hash_from_b64(&head)?,
            last_cp_seq: last_cp_seq.and_then(|s| u64::try_from(s).ok()),
            last_cp_head: last_cp_head.as_deref().map(hash_from_b64).transpose()?,
        })
    }

    async fn apply(
        &self,
        conn: &mut SqliteConnection,
        sensor: Uuid7,
        events: &[Event],
        cps: &[Checkpoint],
    ) -> Result<(Outcome, Vec<Accepted>), IngestError> {
        let sid = sensor.to_string();
        let st = Self::load_sensor(conn, &sid).await?;
        if st.status != "ok" {
            return Err(IngestError::Unauthorized);
        }

        // 1. Split retransmitted events from new ones.
        let mut duplicates = 0u64;
        let mut first_new = events.len();
        for (i, e) in events.iter().enumerate() {
            if e.seq >= st.next_seq {
                first_new = i;
                break;
            }
            let stored: Option<(String,)> =
                sqlx::query_as("SELECT entry_hash FROM events WHERE sensor = ? AND seq = ?")
                    .bind(&sid)
                    .bind(to_i64(e.seq))
                    .fetch_optional(&mut *conn)
                    .await?;
            match stored {
                Some((h,)) if hash_from_b64(&h)? == e.entry_hash() => duplicates += 1,
                Some(_) => {
                    return Err(IngestError::Tampered {
                        code: "fork",
                        message: format!(
                            "event seq {} differs from the stored event at that seq: the chain was forked",
                            e.seq
                        ),
                    })
                }
                // Already purged by retention: nothing left to compare with.
                None => duplicates += 1,
            }
        }
        let new_events = &events[first_new..];

        // 2. New events must continue the stored chain.
        let mut head = st.head;
        let mut next_seq = st.next_seq;
        if let Some(first) = new_events.first() {
            if first.seq > st.next_seq {
                return Err(IngestError::Gap {
                    expected: st.next_seq,
                    found: first.seq,
                });
            }
            match verify_segment(new_events, Some(st.head)) {
                Ok(h) => head = h,
                Err(ChainError::PrevMismatch { index }) => {
                    return Err(IngestError::Tampered {
                        code: "chain_broken",
                        message: format!(
                            "event seq {} does not link to its predecessor",
                            new_events[index].seq
                        ),
                    })
                }
                Err(ChainError::SeqMismatch {
                    expected, found, ..
                }) => {
                    if found > expected {
                        return Err(IngestError::Gap { expected, found });
                    }
                    return Err(IngestError::Tampered {
                        code: "out_of_order",
                        message: format!(
                            "event seq {found} comes where seq {expected} was expected"
                        ),
                    });
                }
                Err(e) => return Err(IngestError::Malformed(e.to_string())),
            }
            next_seq = st.next_seq + new_events.len() as u64;
        }

        // 3. Keys in force, including rotations in this batch.
        let mut keys = Self::load_keys(conn, &sid).await?;
        let mut rotations: Vec<(u64, PublicKey)> = Vec::new();
        for e in new_events {
            if e.kind == Kind::SensorKeyRotated {
                let r = KeyRotation::from_data(&e.data)
                    .and_then(|r| r.verify(&sensor).map(|()| r))
                    .map_err(|err| IngestError::Tampered {
                        code: "invalid_key_rotation",
                        message: format!("key rotation at seq {}: {err}", e.seq),
                    })?;
                if key_at(&keys, e.seq) != Some(r.old_key) {
                    return Err(IngestError::Tampered {
                        code: "invalid_key_rotation",
                        message: format!(
                            "key rotation at seq {} is not signed by the key in force",
                            e.seq
                        ),
                    });
                }
                keys.push((e.seq, r.new_key));
                rotations.push((e.seq, r.new_key));
            }
        }

        // 4. Checkpoints.
        let new_hashes: HashMap<u64, Hash256> =
            new_events.iter().map(|e| (e.seq, e.entry_hash())).collect();
        let mut last_cp = st.last_cp_seq.zip(st.last_cp_head);
        let mut new_cps: Vec<&Checkpoint> = Vec::new();
        for cp in cps {
            if cp.verify_signature().is_err() {
                return Err(IngestError::Tampered {
                    code: "bad_signature",
                    message: format!(
                        "checkpoint at seq {}: the signature does not verify",
                        cp.seq
                    ),
                });
            }
            if key_at(&keys, cp.seq) != Some(cp.key) {
                return Err(IngestError::Tampered {
                    code: "key_mismatch",
                    message: format!(
                        "checkpoint at seq {} is not signed by the key registered for that position",
                        cp.seq
                    ),
                });
            }
            if let Some((ls, lh)) = last_cp {
                if cp.seq == ls {
                    if cp.head == lh {
                        continue; // retransmission
                    }
                    return Err(IngestError::Tampered {
                        code: "fork",
                        message: format!(
                            "two valid checkpoints sign different heads at seq {}",
                            cp.seq
                        ),
                    });
                }
                if cp.seq < ls {
                    let stored: Option<(String,)> =
                        sqlx::query_as("SELECT head FROM checkpoints WHERE sensor = ? AND seq = ?")
                            .bind(&sid)
                            .bind(to_i64(cp.seq))
                            .fetch_optional(&mut *conn)
                            .await?;
                    if let Some((h,)) = stored {
                        if hash_from_b64(&h)? == cp.head {
                            continue; // retransmission
                        }
                    }
                    return Err(IngestError::Tampered {
                        code: "checkpoint_rollback",
                        message: format!(
                            "checkpoint at seq {} comes after a checkpoint at seq {ls}",
                            cp.seq
                        ),
                    });
                }
            }
            if cp.seq >= next_seq {
                return Err(IngestError::Malformed(format!(
                    "checkpoint at seq {} signs events that were not received",
                    cp.seq
                )));
            }
            let expected = match new_hashes.get(&cp.seq) {
                Some(h) => Some(*h),
                None => {
                    let stored: Option<(String,)> = sqlx::query_as(
                        "SELECT entry_hash FROM events WHERE sensor = ? AND seq = ?",
                    )
                    .bind(&sid)
                    .bind(to_i64(cp.seq))
                    .fetch_optional(&mut *conn)
                    .await?;
                    stored.map(|(h,)| hash_from_b64(&h)).transpose()?
                }
            };
            match expected {
                Some(h) if h == cp.head => {}
                Some(_) => {
                    return Err(IngestError::Tampered {
                        code: "head_mismatch",
                        message: format!(
                            "checkpoint at seq {} does not match the event at that seq",
                            cp.seq
                        ),
                    })
                }
                None => {
                    return Err(IngestError::Malformed(format!(
                        "checkpoint at seq {} signs an event that is no longer stored",
                        cp.seq
                    )))
                }
            }
            last_cp = Some((cp.seq, cp.head));
            new_cps.push(cp);
        }

        // 5. Store.
        let now = now_ms();
        let mut accepted = Vec::with_capacity(new_events.len());
        for e in new_events {
            let jcs = e.to_jcs();
            sqlx::query(
                "INSERT INTO events (sensor, seq, id, time, time_ns, kind, agent_id, agent_name, entry_hash, jcs, received_at) \
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            )
            .bind(&sid)
            .bind(to_i64(e.seq))
            .bind(e.id.to_string())
            .bind(e.time.to_string())
            .bind(e.time.unix_nanos().and_then(|n| i64::try_from(n).ok()))
            .bind(e.kind.to_string())
            .bind(&e.agent.id)
            .bind(&e.agent.name)
            .bind(e.entry_hash().to_b64())
            .bind(jcs)
            .bind(now)
            .execute(&mut *conn)
            .await?;
            self.track_agent(conn, e, &sid, now).await?;
            self.track_approval(conn, e, &sid, now).await?;
            accepted.push(Accepted { event: e.clone() });
        }
        for cp in &new_cps {
            sqlx::query(
                "INSERT INTO checkpoints (sensor, seq, head, time, key, jcs, received_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            )
            .bind(&sid)
            .bind(to_i64(cp.seq))
            .bind(cp.head.to_b64())
            .bind(cp.time.to_string())
            .bind(cp.key.to_b64())
            .bind(cp.to_jcs())
            .bind(now)
            .execute(&mut *conn)
            .await?;
        }
        for (from, key) in &rotations {
            sqlx::query(
                "INSERT OR IGNORE INTO sensor_keys (sensor, key, from_seq, added_at) VALUES (?, ?, ?, ?)",
            )
            .bind(&sid)
            .bind(key.to_b64())
            .bind(to_i64(*from))
            .bind(now)
            .execute(&mut *conn)
            .await?;
        }
        let current_key = keys
            .iter()
            .max_by_key(|(from, _)| *from)
            .map(|(_, k)| k.to_b64());
        sqlx::query(
            "UPDATE sensors SET next_seq = ?, head = ?, last_cp_seq = ?, last_cp_head = ?, \
             last_seen_at = ?, silent_alerted = 0, current_key = COALESCE(?, current_key) WHERE id = ?",
        )
        .bind(to_i64(next_seq))
        .bind(head.to_b64())
        .bind(last_cp.map(|(s, _)| to_i64(s)))
        .bind(last_cp.map(|(_, h)| h.to_b64()))
        .bind(now)
        .bind(current_key)
        .bind(&sid)
        .execute(&mut *conn)
        .await?;

        Ok((
            Outcome {
                stored_seq: next_seq.checked_sub(1),
                stored_events: new_events.len() as u64,
                duplicates,
                stored_checkpoints: new_cps.len() as u64,
            },
            accepted,
        ))
    }

    async fn load_keys(
        conn: &mut SqliteConnection,
        sid: &str,
    ) -> Result<Vec<(u64, PublicKey)>, IngestError> {
        let rows: Vec<(String, i64)> =
            sqlx::query_as("SELECT key, from_seq FROM sensor_keys WHERE sensor = ?")
                .bind(sid)
                .fetch_all(&mut *conn)
                .await?;
        rows.into_iter()
            .map(|(k, from)| {
                PublicKey::from_b64(&k)
                    .map(|k| (u64::try_from(from).unwrap_or(0), k))
                    .map_err(|_| IngestError::Malformed("corrupt stored key".into()))
            })
            .collect()
    }

    async fn track_agent(
        &self,
        conn: &mut SqliteConnection,
        e: &Event,
        sid: &str,
        now: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO agents (id, name, first_seen, last_seen, events, last_sensor) VALUES (?, ?, ?, ?, 1, ?) \
             ON CONFLICT (id) DO UPDATE SET name = CASE WHEN excluded.name <> '' THEN excluded.name ELSE agents.name END, \
             last_seen = excluded.last_seen, events = agents.events + 1, last_sensor = excluded.last_sensor",
        )
        .bind(&e.agent.id)
        .bind(&e.agent.name)
        .bind(now)
        .bind(now)
        .bind(sid)
        .execute(&mut *conn)
        .await?;
        Ok(())
    }

    async fn track_approval(
        &self,
        conn: &mut SqliteConnection,
        e: &Event,
        sid: &str,
        now: i64,
    ) -> Result<(), sqlx::Error> {
        let str_field = |k: &str| {
            e.data
                .get(k)
                .and_then(Value::as_str)
                .map(|s| truncate(s, 256).to_string())
        };
        let Some(request_id) = str_field("request_id") else {
            return Ok(());
        };
        // Approval state only follows what an enforcement point observed.
        // An event declared by the agent (gateway /v1/declared, sensor SDK
        // socket) is kept in the chain as evidence of the claim, but never
        // creates, decides or annotates an approval.
        if is_declared(e) {
            return Ok(());
        }
        match e.kind {
            Kind::ApprovalRequested => {
                let action = str_field("action").unwrap_or_default();
                sqlx::query(
                    "INSERT INTO approvals (request_id, sensor, action, agent_id, details, requested_at, requested_seq, expires_at) \
                     VALUES (?, ?, ?, ?, '{}', ?, ?, ?) \
                     ON CONFLICT (request_id) DO UPDATE SET requested_seq = excluded.requested_seq \
                     WHERE approvals.sensor = excluded.sensor AND approvals.requested_seq IS NULL",
                )
                .bind(&request_id)
                .bind(sid)
                .bind(action)
                .bind(&e.agent.id)
                .bind(now)
                .bind(to_i64(e.seq))
                .bind(now + self.approval_timeout_ms)
                .execute(&mut *conn)
                .await?;
            }
            Kind::ApprovalDecided => {
                let recorded = str_field("decision").unwrap_or_default();
                let row: Option<(String, String)> =
                    sqlx::query_as("SELECT status, sensor FROM approvals WHERE request_id = ?")
                        .bind(&request_id)
                        .fetch_optional(&mut *conn)
                        .await?;
                let Some((status, owner)) = row else {
                    return Ok(());
                };
                if owner != sid {
                    return Ok(());
                }
                let normalized = match recorded.as_str() {
                    "approved" | "approve" | "allow" | "allowed" => "approved",
                    "denied" | "deny" | "rejected" | "reject" | "block" | "blocked" => "denied",
                    "expired" | "timeout" => "expired",
                    _ => "",
                };
                if status == "pending" && !normalized.is_empty() {
                    sqlx::query(
                        "UPDATE approvals SET status = ?, decided_by = ?, decided_at = ?, recorded_seq = ? \
                         WHERE request_id = ?",
                    )
                    .bind(normalized)
                    .bind(str_field("approver"))
                    .bind(now)
                    .bind(to_i64(e.seq))
                    .bind(&request_id)
                    .execute(&mut *conn)
                    .await?;
                } else {
                    sqlx::query("UPDATE approvals SET recorded_seq = ? WHERE request_id = ?")
                        .bind(to_i64(e.seq))
                        .bind(&request_id)
                        .execute(&mut *conn)
                        .await?;
                    if status != "pending" && !normalized.is_empty() && normalized != status {
                        // The gateway recorded a decision other than the human one.
                        sqlx::query(
                            "INSERT INTO alerts (created_at, source, code, title, level, sensor, seq, agent_id, details, updated_at) \
                             VALUES (?, 'integrity', 'approval_mismatch', 'Recorded approval differs from the decision taken', 'high', ?, ?, ?, ?, ?)",
                        )
                        .bind(now)
                        .bind(sid)
                        .bind(to_i64(e.seq))
                        .bind(&e.agent.id)
                        .bind(json!({"request_id": request_id, "decided": status, "recorded": normalized}).to_string())
                        .bind(now)
                        .execute(&mut *conn)
                        .await?;
                    }
                }
            }
            _ => {}
        }
        Ok(())
    }
}

/// True for an event declared by the agent rather than observed: marked
/// `data.source = "declared"`, or carrying the members that the sensor's SDK
/// socket and the gateway add to declared events (sensors that predate the
/// `source` marker).
fn is_declared(e: &Event) -> bool {
    e.data.get("source").and_then(Value::as_str) == Some("declared")
        || [
            "peer_uid",
            "peer_pid",
            "sdk",
            "declared_id",
            "declared_agent_id",
        ]
        .iter()
        .any(|k| e.data.contains_key(*k))
}

/// The key in force at `seq`: the one registered from the highest position
/// at or before `seq`.
fn key_at(keys: &[(u64, PublicKey)], seq: u64) -> Option<PublicKey> {
    keys.iter()
        .filter(|(from, _)| *from <= seq)
        .max_by_key(|(from, _)| *from)
        .or_else(|| keys.iter().min_by_key(|(from, _)| *from))
        .map(|(_, k)| *k)
}

fn parse_events(sensor: Uuid7, lines: &[Vec<u8>]) -> Result<Vec<Event>, IngestError> {
    lines
        .iter()
        .enumerate()
        .map(|(i, bytes)| {
            let e = Event::parse(bytes)
                .map_err(|err| IngestError::Malformed(format!("event {i}: {err}")))?;
            if e.to_jcs() != *bytes {
                return Err(IngestError::Malformed(format!(
                    "event {i} is not in canonical (RFC 8785) form"
                )));
            }
            if e.sensor != sensor {
                return Err(IngestError::Tampered {
                    code: "sensor_mismatch",
                    message: format!("event {i} belongs to another sensor"),
                });
            }
            Ok(e)
        })
        .collect()
}

fn parse_checkpoints(sensor: Uuid7, lines: &[Vec<u8>]) -> Result<Vec<Checkpoint>, IngestError> {
    let mut out: Vec<Checkpoint> = lines
        .iter()
        .enumerate()
        .map(|(i, bytes)| {
            let c = Checkpoint::parse(bytes)
                .map_err(|err| IngestError::Malformed(format!("checkpoint {i}: {err}")))?;
            if c.to_jcs() != *bytes {
                return Err(IngestError::Malformed(format!(
                    "checkpoint {i} is not in canonical (RFC 8785) form"
                )));
            }
            if c.sensor != sensor {
                return Err(IngestError::Tampered {
                    code: "sensor_mismatch",
                    message: format!("checkpoint {i} belongs to another sensor"),
                });
            }
            Ok(c)
        })
        .collect::<Result<_, _>>()?;
    out.sort_by_key(|c| c.seq);
    Ok(out)
}

/// Event lines and checkpoint lines of a batch.
pub type BatchLines = (Vec<Vec<u8>>, Vec<Vec<u8>>);

/// Splits an NDJSON body into event and checkpoint lines (HTTP ingestion).
/// Lines with a `"type"` member are checkpoints (SPEC §7).
pub fn split_ndjson(body: &[u8]) -> Result<BatchLines, IngestError> {
    let mut events = Vec::new();
    let mut cps = Vec::new();
    for (i, line) in body.split(|b| *b == b'\n').enumerate() {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        if line.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        if line.len() > undenia_format::MAX_LINE_BYTES {
            return Err(IngestError::Malformed(format!(
                "line {} is too long",
                i + 1
            )));
        }
        match undenia_format::Line::parse(line) {
            Ok(undenia_format::Line::Event(_)) => events.push(line.to_vec()),
            Ok(undenia_format::Line::Checkpoint(_)) => cps.push(line.to_vec()),
            Err(e) => return Err(IngestError::Malformed(format!("line {}: {e}", i + 1))),
        }
    }
    Ok((events, cps))
}
