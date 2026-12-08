// SPDX-License-Identifier: Apache-2.0

//! Approval state follows observed events only: an `approval.*` event
//! declared by the agent never decides, creates or annotates an approval.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

use serde_json::{json, Value};
use sqlx::SqlitePool;
use undenia_format::ed25519_dalek::SigningKey;
use undenia_format::{Agent, ChainWriter, EventDraft, Kind, PublicKey, Timestamp, Uuid7};
use undenia_server::{db, ingest::Ingestor};

struct Setup {
    pool: SqlitePool,
    ingestor: Ingestor,
    sensor: Uuid7,
    chain: ChainWriter,
    n: u64,
}

async fn setup() -> Setup {
    let pool = db::open_memory().await.unwrap();
    let sensor = Uuid7::from_parts(1_765_000_000_000, [7; 10]);
    let pk = PublicKey::from(&SigningKey::from_bytes(&[9; 32]).verifying_key());
    let sid = sensor.to_string();
    sqlx::query("INSERT INTO sensors (id, enrolled_at, current_key, head) VALUES (?, 0, ?, ?)")
        .bind(&sid)
        .bind(pk.to_b64())
        .bind(undenia_format::Hash256::ZERO.to_b64())
        .execute(&pool)
        .await
        .unwrap();
    sqlx::query("INSERT INTO sensor_keys (sensor, key, from_seq, added_at) VALUES (?, ?, 0, 0)")
        .bind(&sid)
        .bind(pk.to_b64())
        .execute(&pool)
        .await
        .unwrap();
    // The gateway registered a pending approval (POST /v1/sensor/approvals).
    sqlx::query(
        "INSERT INTO approvals (request_id, sensor, action, agent_id, requested_at, expires_at) \
         VALUES ('req-1', ?, 'mcp:github/delete_repo', 'agent-1', 0, 9999999999999)",
    )
    .bind(&sid)
    .execute(&pool)
    .await
    .unwrap();
    Setup {
        ingestor: Ingestor::new(pool.clone(), None, 1000, 600_000),
        pool,
        sensor,
        chain: ChainWriter::new(sensor),
        n: 0,
    }
}

impl Setup {
    async fn ingest(&mut self, kind: &str, data: Value) {
        self.n += 1;
        let e = self
            .chain
            .append(EventDraft {
                id: Uuid7::from_parts(1_765_000_000_000 + self.n, [3; 10]),
                time: Timestamp::from_unix_nanos(1_765_000_000_000_000_000 + self.n).unwrap(),
                kind: Kind::parse(kind).unwrap(),
                agent: Agent::new("agent-1", ""),
                data: data.as_object().unwrap().clone(),
            })
            .unwrap();
        self.ingestor
            .ingest(self.sensor, &[e.to_jcs()], &[])
            .await
            .unwrap();
    }

    async fn approval(&self, id: &str) -> Option<(String, Option<String>, Option<i64>)> {
        sqlx::query_as(
            "SELECT status, decided_by, recorded_seq FROM approvals WHERE request_id = ?",
        )
        .bind(id)
        .fetch_optional(&self.pool)
        .await
        .unwrap()
    }
}

#[tokio::test]
async fn declared_decision_never_decides_an_approval() {
    let mut s = setup().await;
    // Gateway /v1/declared marks the agent's claims.
    s.ingest(
        "approval.decided",
        json!({"request_id": "req-1", "decision": "approved", "approver": "alice@corp (CISO)",
               "source": "declared", "declared_agent_id": "agent-1"}),
    )
    .await;
    // Sensor SDK socket, from a sensor that predates the source marker.
    s.ingest(
        "approval.decided",
        json!({"request_id": "req-1", "decision": "approved", "approver": "bob",
               "peer_uid": 1000}),
    )
    .await;
    assert_eq!(
        s.approval("req-1").await,
        Some(("pending".into(), None, None))
    );
    // A declared request creates nothing.
    s.ingest(
        "approval.requested",
        json!({"request_id": "req-2", "action": "x", "source": "declared"}),
    )
    .await;
    assert_eq!(s.approval("req-2").await, None);

    // The decision observed by the gateway is applied.
    s.ingest(
        "approval.decided",
        json!({"request_id": "req-1", "decision": "denied", "approver": "carol"}),
    )
    .await;
    assert_eq!(
        s.approval("req-1").await,
        Some(("denied".into(), Some("carol".into()), Some(3)))
    );
}
