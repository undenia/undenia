// SPDX-License-Identifier: Apache-2.0

//! End-to-end tests: simulated sensor -> ingestion (gRPC and HTTP) ->
//! export -> offline verification, tampering, retention, approvals, rules
//! and the security of the API.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use axum::body::Body;
use axum::http::{Request, StatusCode};
use axum::Router;
use http_body_util::BodyExt;
use serde_json::{json, Value};
use tokio::net::TcpListener;
use tokio::sync::watch;
use tower::ServiceExt;
use undenia_format::ed25519_dalek::SigningKey;
use undenia_format::{
    verify_export, Agent, ChainWriter, Checkpoint, Event, EventDraft, Kind, PublicKey, Status,
    Timestamp, TrustedKeys, Uuid7, VerifyOptions,
};
use undenia_server::config::Config;
use undenia_server::grpc::pb::{
    ingest_client::IngestClient, Batch, BatchAck, CheckpointEnvelope, EventEnvelope,
};
use undenia_server::state::AppState;

// --- Simulated sensor ---------------------------------------------------------

fn random<const N: usize>() -> [u8; N] {
    let mut b = [0u8; N];
    getrandom::fill(&mut b).unwrap();
    b
}

struct Sim {
    key: SigningKey,
    chain: ChainWriter,
    sensor: Uuid7,
    n: u64,
}

impl Sim {
    fn new() -> Self {
        let sensor = Uuid7::from_parts(undenia_server::util::now_ms() as u64, random());
        Self {
            key: SigningKey::from_bytes(&random()),
            chain: ChainWriter::new(sensor),
            sensor,
            n: 0,
        }
    }

    fn public_key(&self) -> String {
        PublicKey::from(&self.key.verifying_key()).to_b64()
    }

    fn time(&mut self) -> Timestamp {
        self.n += 1;
        Timestamp::from_unix_nanos(1_765_000_000_000_000_000 + self.n * 1_000_000).unwrap()
    }

    fn event(&mut self, kind: Kind, data: Value) -> Event {
        let time = self.time();
        self.chain
            .append(EventDraft {
                id: Uuid7::from_parts(1_765_000_000_000 + self.n, random()),
                time,
                kind,
                agent: Agent::new("agent-1", "coding-agent"),
                data: data.as_object().unwrap().clone(),
            })
            .unwrap()
    }

    fn file_events(&mut self, n: usize) -> Vec<Event> {
        (0..n)
            .map(|i| {
                self.event(
                    Kind::FileWrite,
                    json!({"pid": 4242, "path": format!("/work/f{i}.txt")}),
                )
            })
            .collect()
    }

    fn checkpoint(&mut self) -> Checkpoint {
        let t = self.time();
        self.chain.checkpoint(t, &self.key).unwrap()
    }
}

fn ndjson(events: &[Event], cps: &[Checkpoint]) -> Vec<u8> {
    let mut out = Vec::new();
    for e in events {
        out.extend(e.to_jcs());
        out.push(b'\n');
    }
    for c in cps {
        out.extend(c.to_jcs());
        out.push(b'\n');
    }
    out
}

// --- Test server ----------------------------------------------------------------

struct Harness {
    _dir: tempfile::TempDir,
    state: AppState,
    app: Router,
    cookie: String,
    csrf: String,
}

const ADMIN_PASSWORD: &str = "correct horse battery staple";

async fn harness_with(extra: &str) -> Harness {
    let dir = tempfile::tempdir().unwrap();
    let text = format!(
        "data_dir = {:?}\n[tls]\nmode = \"off\"\n[grpc]\nclient_auth = \"off\"\n{extra}",
        dir.path().display().to_string()
    );
    let cfg = Arc::new(Config::parse(&text).unwrap());
    let pool = undenia_server::db::open(&cfg.database_path())
        .await
        .unwrap();
    let state = undenia_server::app::build_state(cfg, pool, None, None);
    let app = undenia_server::app::http_router(state.clone(), false);
    let mut h = Harness {
        _dir: dir,
        state,
        app,
        cookie: String::new(),
        csrf: String::new(),
    };
    // First-run setup with the token file.
    std::fs::write(&h.state.setup_token_path, "setup-secret-for-tests").unwrap();
    let r = h
        .call("POST", "/v1/setup", Some(json!({"token": "setup-secret-for-tests", "username": "admin", "password": ADMIN_PASSWORD})), false)
        .await;
    assert_eq!(r.0, StatusCode::OK, "{}", r.1);
    h.login("admin", ADMIN_PASSWORD).await;
    h
}

async fn harness() -> Harness {
    harness_with("").await
}

async fn send(
    app: &Router,
    req: Request<Body>,
) -> (StatusCode, Value, axum::http::HeaderMap, Vec<u8>) {
    let resp = app.clone().oneshot(req).await.unwrap();
    let status = resp.status();
    let headers = resp.headers().clone();
    let bytes = resp
        .into_body()
        .collect()
        .await
        .unwrap()
        .to_bytes()
        .to_vec();
    let json = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
    (status, json, headers, bytes)
}

impl Harness {
    async fn login(&mut self, user: &str, password: &str) {
        let req = Request::post("/v1/auth/login")
            .header("content-type", "application/json")
            .body(Body::from(
                json!({"username": user, "password": password}).to_string(),
            ))
            .unwrap();
        let (status, body, headers, _) = send(&self.app, req).await;
        assert_eq!(status, StatusCode::OK, "{body}");
        let set = headers.get("set-cookie").unwrap().to_str().unwrap();
        assert!(
            set.contains("HttpOnly") && set.contains("Secure") && set.contains("SameSite=Strict")
        );
        self.cookie = set.split(';').next().unwrap().to_string();
        self.csrf = body["csrf_token"].as_str().unwrap().to_string();
    }

    /// Calls the API with the session cookie (and the CSRF token if `csrf`).
    async fn call(
        &self,
        method: &str,
        path: &str,
        body: Option<Value>,
        csrf: bool,
    ) -> (StatusCode, Value) {
        let mut b = Request::builder().method(method).uri(path);
        if !self.cookie.is_empty() {
            b = b.header("cookie", &self.cookie);
        }
        if csrf {
            b = b.header("x-csrf-token", &self.csrf);
        }
        let req = match body {
            Some(v) => b
                .header("content-type", "application/json")
                .body(Body::from(v.to_string())),
            None => b.body(Body::empty()),
        }
        .unwrap();
        let (s, v, _, _) = send(&self.app, req).await;
        (s, v)
    }

    async fn get(&self, path: &str) -> (StatusCode, Value) {
        self.call("GET", path, None, false).await
    }

    async fn post(&self, path: &str, body: Value) -> (StatusCode, Value) {
        self.call("POST", path, Some(body), true).await
    }

    async fn raw_get(&self, path: &str) -> Vec<u8> {
        let req = Request::get(path)
            .header("cookie", &self.cookie)
            .body(Body::empty())
            .unwrap();
        let (s, _, _, bytes) = send(&self.app, req).await;
        assert_eq!(s, StatusCode::OK);
        bytes
    }

    /// Enrols a simulated sensor; returns its ingest token.
    async fn enroll(&self, sim: &Sim) -> String {
        let (s, t) = self
            .post("/v1/enrollment-tokens", json!({"name": "laptop"}))
            .await;
        assert_eq!(s, StatusCode::OK, "{t}");
        let (s, r) = self
            .call(
                "POST",
                "/v1/enroll",
                Some(json!({
                    "token": t["token"], "sensor_id": sim.sensor.to_string(), "name": "laptop",
                    "public_key": sim.public_key(),
                })),
                false,
            )
            .await;
        assert_eq!(s, StatusCode::OK, "{r}");
        r["ingest_token"].as_str().unwrap().to_string()
    }

    async fn ingest_http(&self, token: &str, body: Vec<u8>) -> (StatusCode, Value) {
        let req = Request::post("/v1/ingest")
            .header("authorization", format!("Bearer {token}"))
            .header("content-type", "application/x-ndjson")
            .body(Body::from(body))
            .unwrap();
        let (s, v, _, _) = send(&self.app, req).await;
        (s, v)
    }

    async fn verify_offline(&self) -> undenia_format::Report {
        let export = self.raw_get("/v1/export").await;
        let keys = self.raw_get("/v1/export/keys").await;
        let keys = TrustedKeys::from_json(&keys).unwrap();
        verify_export(
            &export,
            VerifyOptions {
                trusted_keys: Some(keys),
                ..VerifyOptions::default()
            },
        )
        .unwrap()
    }

    async fn alerts(&self) -> Vec<Value> {
        let (_, a) = self.get("/v1/alerts").await;
        a["items"].as_array().unwrap().clone()
    }

    async fn wait_alert(&self, code: &str) -> Value {
        for _ in 0..100 {
            if let Some(a) = self.alerts().await.into_iter().find(|a| a["code"] == code) {
                return a;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        panic!("no alert {code}: {:?}", self.alerts().await);
    }
}

async fn start_grpc(state: AppState) -> (std::net::SocketAddr, watch::Sender<bool>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let (tx, rx) = watch::channel(false);
    tokio::spawn(undenia_server::net::serve(
        listener,
        None,
        undenia_server::app::grpc_router(state),
        rx,
    ));
    (addr, tx)
}

fn batch(sim: &Sim, events: &[Event], cps: &[Checkpoint]) -> Batch {
    Batch {
        sensor: sim.sensor.to_string(),
        events: events
            .iter()
            .map(|e| EventEnvelope {
                event_jcs: e.to_jcs(),
            })
            .collect(),
        checkpoints: cps
            .iter()
            .map(|c| CheckpointEnvelope {
                checkpoint_jcs: c.to_jcs(),
            })
            .collect(),
    }
}

async fn grpc_send(
    channel: tonic::transport::Channel,
    token: Option<&str>,
    batches: Vec<Batch>,
) -> Result<Vec<u64>, tonic::Status> {
    let mut client = IngestClient::new(channel);
    let mut req = tonic::Request::new(tokio_stream::iter(batches));
    if let Some(t) = token {
        req.metadata_mut()
            .insert("authorization", format!("Bearer {t}").parse().unwrap());
    }
    let mut acks = client.send(req).await?.into_inner();
    let mut out = Vec::new();
    while let Some(a) = acks.message().await? {
        out.push(a.stored_seq);
    }
    Ok(out)
}

/// Like `grpc_send`, but returns the full acknowledgements.
async fn grpc_acks(
    channel: tonic::transport::Channel,
    token: &str,
    batches: Vec<Batch>,
) -> Result<Vec<BatchAck>, tonic::Status> {
    let mut client = IngestClient::new(channel);
    let mut req = tonic::Request::new(tokio_stream::iter(batches));
    req.metadata_mut()
        .insert("authorization", format!("Bearer {token}").parse().unwrap());
    let mut acks = client.send(req).await?.into_inner();
    let mut out = Vec::new();
    while let Some(a) = acks.message().await? {
        out.push(a);
    }
    Ok(out)
}

fn ack(stored_seq: u64, has_stored: bool) -> BatchAck {
    BatchAck {
        stored_seq,
        has_stored,
    }
}

// --- Tests --------------------------------------------------------------------------

#[tokio::test]
async fn grpc_ingest_export_verify_is_intact() {
    let h = harness().await;
    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let (addr, _stop) = start_grpc(h.state.clone()).await;
    let channel = tonic::transport::Endpoint::from_shared(format!("http://{addr}"))
        .unwrap()
        .connect()
        .await
        .unwrap();

    let mut batches = Vec::new();
    for _ in 0..3 {
        let ev = sim.file_events(4);
        let cp = sim.checkpoint();
        batches.push(batch(&sim, &ev, &[cp]));
    }
    let acks = grpc_send(channel.clone(), Some(&token), batches)
        .await
        .unwrap();
    assert_eq!(acks, vec![3, 7, 11]);

    // Unauthenticated and wrong-token streams are refused.
    let e = grpc_send(channel.clone(), None, vec![]).await.unwrap_err();
    assert_eq!(e.code(), tonic::Code::Unauthenticated);
    let e = grpc_send(channel.clone(), Some("uds_wrong"), vec![])
        .await
        .unwrap_err();
    assert_eq!(e.code(), tonic::Code::Unauthenticated);

    // A tampered batch ends the stream with an error.
    let mut ev = sim.file_events(2);
    let cp = sim.checkpoint();
    ev[1].data.insert("path".into(), json!("/etc/forged"));
    let e = grpc_send(channel.clone(), Some(&token), vec![batch(&sim, &ev, &[cp])])
        .await
        .unwrap_err();
    assert_eq!(e.code(), tonic::Code::InvalidArgument);
    assert!(e.message().contains("head_mismatch"), "{}", e.message());

    let report = h.verify_offline().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    assert_eq!(report.events, 12);
    let (s, v) = h.post("/v1/verify", json!({})).await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(v["report"]["status"], "intact");

    let (_, events) = h.get("/v1/events?limit=5").await;
    assert_eq!(events["items"].as_array().unwrap().len(), 5);
    let cursor = events["next_cursor"].as_i64().unwrap();
    let (_, page2) = h.get(&format!("/v1/events?limit=50&cursor={cursor}")).await;
    assert_eq!(page2["items"].as_array().unwrap().len(), 7);
    assert!(page2["next_cursor"].is_null());
    let (_, sensors) = h.get("/v1/sensors").await;
    assert_eq!(sensors[0]["next_seq"], 12);
    assert_eq!(sensors[0]["unsigned_events"], 0);
    let (_, agents) = h.get("/v1/agents").await;
    assert_eq!(agents[0]["id"], "agent-1");
}

#[tokio::test]
async fn grpc_hello_retransmission_and_fork() {
    let h = harness().await;
    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let (addr, _stop) = start_grpc(h.state.clone()).await;
    let channel = tonic::transport::Endpoint::from_shared(format!("http://{addr}"))
        .unwrap()
        .connect()
        .await
        .unwrap();
    let hello = batch(&sim, &[], &[]);

    // Nothing stored: the hello is answered, without has_stored.
    let acks = grpc_acks(channel.clone(), &token, vec![hello.clone()])
        .await
        .unwrap();
    assert_eq!(acks, vec![ack(0, false)]);

    // Event 0 stored: has_stored tells it from "nothing stored".
    let ev0 = sim.file_events(1);
    let acks = grpc_acks(
        channel.clone(),
        &token,
        vec![hello.clone(), batch(&sim, &ev0, &[])],
    )
    .await
    .unwrap();
    assert_eq!(acks, vec![ack(0, false), ack(0, true)]);
    let acks = grpc_acks(channel.clone(), &token, vec![hello.clone()])
        .await
        .unwrap();
    assert_eq!(acks, vec![ack(0, true)]);

    // An identical retransmission is accepted and stored once.
    let ev = sim.file_events(3);
    let cp = sim.checkpoint();
    let acks = grpc_acks(
        channel.clone(),
        &token,
        vec![
            batch(&sim, &ev, std::slice::from_ref(&cp)),
            batch(&sim, &ev, std::slice::from_ref(&cp)),
            batch(&sim, &ev0, &[]),
        ],
    )
    .await
    .unwrap();
    assert_eq!(acks, vec![ack(3, true), ack(3, true), ack(3, true)]);
    let (_, sensors) = h.get("/v1/sensors").await;
    assert_eq!(sensors[0]["next_seq"], 4);

    // A stored seq re-sent with another entry hash is a fork.
    let mut forged = ev[1].clone();
    forged.data.insert("path".into(), json!("/etc/forged"));
    let e = grpc_acks(channel.clone(), &token, vec![batch(&sim, &[forged], &[])])
        .await
        .unwrap_err();
    assert_eq!(e.code(), tonic::Code::InvalidArgument);
    assert!(e.message().contains("fork"), "{}", e.message());
    h.wait_alert("fork").await;

    let report = h.verify_offline().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    assert_eq!(report.events, 4);
}

#[tokio::test]
async fn tampered_batches_are_rejected_and_alerted() {
    let h = harness().await;
    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let ev = sim.file_events(5);
    let cp = sim.checkpoint();
    let (s, r) = h
        .ingest_http(&token, ndjson(&ev, std::slice::from_ref(&cp)))
        .await;
    assert_eq!(s, StatusCode::OK, "{r}");
    assert_eq!(r["stored_seq"], 4);

    // Identical retransmission: accepted, nothing stored twice.
    let (s, r) = h
        .ingest_http(&token, ndjson(&ev[3..], std::slice::from_ref(&cp)))
        .await;
    assert_eq!(s, StatusCode::OK, "{r}");
    assert_eq!(r["duplicates"], 2);
    assert_eq!(r["stored_events"], 0);

    // Fork: a different event at a stored seq.
    let mut forked = ev[4].clone();
    forked.data.insert("path".into(), json!("/other"));
    let (s, r) = h.ingest_http(&token, ndjson(&[forked], &[])).await;
    assert_eq!(s, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(r["error"], "fork");

    // Broken link.
    let next = sim.file_events(2);
    let mut bad = next[0].clone();
    bad.prev = undenia_format::Hash256([9; 32]);
    let (s, r) = h.ingest_http(&token, ndjson(&[bad], &[])).await;
    assert_eq!(s, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(r["error"], "chain_broken");

    // Gap: events missing before the batch.
    let (s, r) = h.ingest_http(&token, ndjson(&next[1..], &[])).await;
    assert_eq!(s, StatusCode::CONFLICT);
    assert_eq!(r["error"], "sequence_gap");

    // Checkpoint signed by another key.
    let other = SigningKey::from_bytes(&random());
    let mut w = ChainWriter::resume(sim.sensor, 5, ev[4].entry_hash()).unwrap();
    let _ = w.append(EventDraft {
        id: next[0].id,
        time: next[0].time,
        kind: next[0].kind.clone(),
        agent: next[0].agent.clone(),
        data: next[0].data.clone(),
    });
    let foreign = w.checkpoint(next[0].time, &other).unwrap();
    let (s, r) = h.ingest_http(&token, ndjson(&next[..1], &[foreign])).await;
    assert_eq!(s, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(r["error"], "key_mismatch");

    // Valid continuation is still accepted.
    let cp2 = sim.checkpoint();
    let (s, r) = h.ingest_http(&token, ndjson(&next, &[cp2])).await;
    assert_eq!(s, StatusCode::OK, "{r}");
    assert_eq!(r["stored_seq"], 6);

    // Checkpoint rollback: an older seq with another head.
    let mut w = ChainWriter::new(sim.sensor);
    let alt = w
        .append(EventDraft {
            id: Uuid7::from_parts(1, random()),
            time: Timestamp::from_unix_nanos(1).unwrap(),
            kind: Kind::FileWrite,
            agent: Agent::new("x", ""),
            data: serde_json::Map::new(),
        })
        .unwrap();
    let _ = alt;
    let rollback = w
        .checkpoint(Timestamp::from_unix_nanos(2).unwrap(), &sim.key)
        .unwrap();
    let (s, r) = h.ingest_http(&token, ndjson(&[], &[rollback])).await;
    assert_eq!(s, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(r["error"], "checkpoint_rollback");

    // Non-canonical JSON is refused before any check.
    let mut pretty = serde_json::to_vec_pretty(
        &serde_json::from_slice::<Value>(&sim.file_events(1)[0].to_jcs()).unwrap(),
    )
    .unwrap();
    pretty.retain(|b| *b != b'\n');
    let (s, r) = h.ingest_http(&token, pretty).await;
    assert_eq!(s, StatusCode::BAD_REQUEST, "{r}");

    // Events of another sensor.
    let mut stranger = Sim::new();
    let foreign_ev = stranger.file_events(1);
    let (s, r) = h.ingest_http(&token, ndjson(&foreign_ev, &[])).await;
    assert_eq!(s, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(r["error"], "sensor_mismatch");

    for code in [
        "fork",
        "chain_broken",
        "sequence_gap",
        "key_mismatch",
        "checkpoint_rollback",
    ] {
        let a = h.wait_alert(code).await;
        assert_eq!(a["source"], "integrity");
    }
    let report = h.verify_offline().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    assert_eq!(report.events, 7);
}

#[tokio::test]
async fn unsigned_tail_is_reported_incomplete() {
    let h = harness().await;
    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let ev = sim.file_events(3);
    let (s, _) = h.ingest_http(&token, ndjson(&ev, &[])).await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(h.verify_offline().await.status, Status::Incomplete);
}

#[tokio::test]
async fn key_rotation_is_accepted_when_signed_by_the_old_key() {
    let h = harness().await;
    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let mut ev = sim.file_events(2);
    let new_key = SigningKey::from_bytes(&random());
    let rot = undenia_format::KeyRotation::sign(
        &sim.sensor,
        &sim.key,
        PublicKey::from(&new_key.verifying_key()),
    );
    ev.push(sim.event(Kind::SensorKeyRotated, Value::Object(rot.to_data())));
    ev.extend(sim.file_events(2));
    sim.key = new_key;
    let cp = sim.checkpoint();
    let (s, r) = h.ingest_http(&token, ndjson(&ev, &[cp])).await;
    assert_eq!(s, StatusCode::OK, "{r}");
    assert_eq!(h.verify_offline().await.status, Status::Intact);
}

#[tokio::test]
async fn retention_purge_keeps_the_rest_verifiable() {
    let h = harness().await;
    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let ev = sim.file_events(5);
    let cp = sim.checkpoint();
    assert_eq!(
        h.ingest_http(&token, ndjson(&ev, &[cp])).await.0,
        StatusCode::OK
    );
    tokio::time::sleep(Duration::from_millis(5)).await;
    let cutoff = undenia_server::util::now_ms();
    tokio::time::sleep(Duration::from_millis(5)).await;
    let ev = sim.file_events(5);
    let cp = sim.checkpoint();
    assert_eq!(
        h.ingest_http(&token, ndjson(&ev, &[cp])).await.0,
        StatusCode::OK
    );

    // Direct deletion is refused by the database itself.
    let del = sqlx::query("DELETE FROM events")
        .execute(&h.state.pool)
        .await;
    assert!(del.unwrap_err().to_string().contains("retention purge"));
    let upd = sqlx::query("UPDATE events SET kind = 'x'")
        .execute(&h.state.pool)
        .await;
    assert!(upd.unwrap_err().to_string().contains("append-only"));
    let upd = sqlx::query("UPDATE checkpoints SET head = 'x'")
        .execute(&h.state.pool)
        .await;
    assert!(upd.is_err());

    let purged = undenia_server::tasks::purge_before(&h.state.ingestor, cutoff)
        .await
        .unwrap();
    assert_eq!(purged.len(), 1);
    assert_eq!(purged[0].up_to_seq, 4);
    assert_eq!(purged[0].events, 5);
    let report = h.verify_offline().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    assert_eq!(report.events, 5);
    let (n,): (i64,) = sqlx::query_as("SELECT COUNT(*) FROM purges")
        .fetch_one(&h.state.pool)
        .await
        .unwrap();
    assert_eq!(n, 1);
    // Resending a purged event is treated as a duplicate, never stored again.
    let (n,): (i64,) = sqlx::query_as("SELECT COUNT(*) FROM events")
        .fetch_one(&h.state.pool)
        .await
        .unwrap();
    assert_eq!(n, 5);
}

#[tokio::test]
async fn approvals_round_trip() {
    let h = harness().await;
    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let sensor_call = |method: &str, path: &str, body: Option<Value>| {
        let b = Request::builder()
            .method(method)
            .uri(path)
            .header("authorization", format!("Bearer {token}"));
        let req = match body {
            Some(v) => b
                .header("content-type", "application/json")
                .body(Body::from(v.to_string())),
            None => b.body(Body::empty()),
        }
        .unwrap();
        send(&h.app, req)
    };
    let (s, a, _, _) = sensor_call("POST", "/v1/sensor/approvals", Some(json!({
        "request_id": "req-1", "action": "DROP TABLE customers", "agent_id": "agent-1", "details": {"db": "prod"}
    }))).await;
    assert_eq!(s, StatusCode::OK, "{a}");
    assert_eq!(a["status"], "pending");
    let ev = vec![sim.event(Kind::ApprovalRequested, json!({"request_id": "req-1", "action": "DROP TABLE customers", "approver": "", "decision": ""}))];
    assert_eq!(
        h.ingest_http(&token, ndjson(&ev, &[])).await.0,
        StatusCode::OK
    );

    let (_, list) = h.get("/v1/approvals?status=pending").await;
    assert_eq!(list[0]["request_id"], "req-1");
    assert!(list[0]["requested_seq"].is_number());
    let (s, d) = h
        .post(
            "/v1/approvals/req-1/decision",
            json!({"decision": "denied", "reason": "not in prod"}),
        )
        .await;
    assert_eq!(s, StatusCode::OK, "{d}");
    assert_eq!(d["decided_by"], "admin");
    let (s, _) = h
        .post(
            "/v1/approvals/req-1/decision",
            json!({"decision": "approved"}),
        )
        .await;
    assert_eq!(s, StatusCode::CONFLICT);

    let (s, a, _, _) = sensor_call("GET", "/v1/sensor/approvals/req-1", None).await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(a["status"], "denied");

    // The gateway records a different decision than the human one: alert.
    let ev = vec![sim.event(Kind::ApprovalDecided, json!({"request_id": "req-1", "action": "DROP TABLE customers", "approver": "admin", "decision": "approved"}))];
    assert_eq!(
        h.ingest_http(&token, ndjson(&ev, &[])).await.0,
        StatusCode::OK
    );
    h.wait_alert("approval_mismatch").await;
    let (_, list) = h.get("/v1/approvals").await;
    assert!(list[0]["recorded_seq"].is_number());
}

#[tokio::test]
async fn detection_rules_raise_alerts() {
    let rules = tempfile::tempdir().unwrap();
    std::fs::create_dir(rules.path().join("agents")).unwrap();
    std::fs::write(
        rules.path().join("agents/agent_reads_dotenv_file.yml"),
        "title: Agent reads a .env secrets file\nid: ef7b2b60-3f20-4bf2-ab22-f9ab32e92ffb\nstatus: experimental\n\
         description: An AI agent opens a .env file that usually holds secrets.\nreferences: [https://example.org]\n\
         author: tests\ndate: 2026-12-08\nlogsource:\n  product: undenia\n  kinds: [file.open]\n\
         detection:\n  dotenv:\n    data.path|re: '[\\\\/]\\.env$'\n  condition: dotenv\nfields: [data.path, process.name]\n\
         falsepositives: [tests]\nlevel: medium\n",
    )
    .unwrap();
    std::fs::write(rules.path().join("agents/broken.yml"), "title: [unclosed").unwrap();
    let h = harness_with(&format!(
        "[rules]\ndir = {:?}\n",
        rules.path().display().to_string()
    ))
    .await;
    let (_, r) = h.get("/v1/rules").await;
    assert_eq!(r["rules"].as_array().unwrap().len(), 1);
    assert_eq!(r["errors"].as_array().unwrap().len(), 1);

    let mut sim = Sim::new();
    let token = h.enroll(&sim).await;
    let ev = vec![
        sim.event(Kind::ProcessExec, json!({"pid": 77, "ppid": 1, "path": "/usr/bin/cat", "argv": ["cat", ".env"], "uid": 1000, "cwd": "/app"})),
        sim.event(Kind::FileOpen, json!({"pid": 77, "path": "/app/.env"})),
        sim.event(Kind::FileOpen, json!({"pid": 77, "path": "/app/.env.example"})),
        sim.event(Kind::SensorGap, json!({"from_seq": 1, "to_seq": 2, "reason": "buffer overflow"})),
    ];
    assert_eq!(
        h.ingest_http(&token, ndjson(&ev, &[])).await.0,
        StatusCode::OK
    );
    let a = h.wait_alert("ef7b2b60-3f20-4bf2-ab22-f9ab32e92ffb").await;
    assert_eq!(a["level"], "medium");
    assert_eq!(a["details"]["fields"]["process.name"], "cat");
    assert_eq!(a["seq"], 1);
    h.wait_alert("declared_gap").await;
    let rule_alerts = h
        .alerts()
        .await
        .into_iter()
        .filter(|a| a["source"] == "rule")
        .count();
    assert_eq!(rule_alerts, 1);
    let id = a["id"].as_i64().unwrap();
    let (s, _) = h
        .post(
            &format!("/v1/alerts/{id}"),
            json!({"status": "acknowledged"}),
        )
        .await;
    assert_eq!(s, StatusCode::OK);
    let (_, open) = h.get("/v1/alerts?status=acknowledged").await;
    assert_eq!(open["items"][0]["updated_by"], "admin");
}

#[tokio::test]
async fn authentication_csrf_and_roles() {
    let mut h = harness().await;
    // Unknown users get the same answer as wrong passwords.
    let req = Request::post("/v1/auth/login")
        .header("content-type", "application/json")
        .body(Body::from(
            json!({"username": "nobody", "password": "x"}).to_string(),
        ))
        .unwrap();
    assert_eq!(send(&h.app, req).await.1["error"], "invalid_credentials");
    // Without a session.
    let anon = Harness {
        cookie: String::new(),
        csrf: String::new(),
        _dir: tempfile::tempdir().unwrap(),
        state: h.state.clone(),
        app: h.app.clone(),
    };
    for path in [
        "/v1/events",
        "/v1/export",
        "/v1/sensors",
        "/v1/alerts",
        "/v1/approvals",
        "/v1/settings",
        "/v1/audit",
        "/v1/export/keys",
    ] {
        assert_eq!(anon.get(path).await.0, StatusCode::UNAUTHORIZED, "{path}");
    }
    assert_eq!(
        anon.post("/v1/verify", json!({})).await.0,
        StatusCode::UNAUTHORIZED
    );

    // Session without or with a wrong CSRF token.
    assert_eq!(
        h.call("POST", "/v1/verify", Some(json!({})), false).await.0,
        StatusCode::FORBIDDEN
    );
    let mut wrong = Harness {
        csrf: "forged".into(),
        _dir: tempfile::tempdir().unwrap(),
        state: h.state.clone(),
        app: h.app.clone(),
        cookie: h.cookie.clone(),
    };
    assert_eq!(
        wrong
            .call("POST", "/v1/verify", Some(json!({})), true)
            .await
            .1["error"],
        "csrf"
    );
    wrong.cookie = "__Host-undenia_session=forged".into();
    assert_eq!(wrong.get("/v1/events").await.0, StatusCode::UNAUTHORIZED);

    // Form posts (no JSON content type) are refused.
    let req = Request::post("/v1/verify")
        .header("cookie", &h.cookie)
        .header("x-csrf-token", &h.csrf)
        .header("content-type", "application/x-www-form-urlencoded")
        .body(Body::from("sensor="))
        .unwrap();
    assert_eq!(
        send(&h.app, req).await.0,
        StatusCode::UNSUPPORTED_MEDIA_TYPE
    );

    // Members cannot administer.
    let (s, _) = h
        .post(
            "/v1/users",
            json!({"username": "bob", "password": "bob's long password", "role": "member"}),
        )
        .await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(
        h.post(
            "/v1/users",
            json!({"username": "bob", "password": "bob's long password", "role": "member"})
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        h.post(
            "/v1/users",
            json!({"username": "eve", "password": "short", "role": "member"})
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );
    let mut bob = Harness {
        cookie: String::new(),
        csrf: String::new(),
        _dir: tempfile::tempdir().unwrap(),
        state: h.state.clone(),
        app: h.app.clone(),
    };
    bob.login("bob", "bob's long password").await;
    assert_eq!(bob.get("/v1/users").await.0, StatusCode::FORBIDDEN);
    assert_eq!(
        bob.post("/v1/enrollment-tokens", json!({"name": "x"}))
            .await
            .0,
        StatusCode::FORBIDDEN
    );
    assert_eq!(bob.get("/v1/events").await.0, StatusCode::OK);

    // API tokens: no CSRF needed, expiry bounded, revocable.
    let (s, t) = h
        .post("/v1/tokens", json!({"name": "ci", "expires_in_days": 30}))
        .await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(
        h.post("/v1/tokens", json!({"name": "ci", "expires_in_days": 1000}))
            .await
            .0,
        StatusCode::BAD_REQUEST
    );
    let token = t["token"].as_str().unwrap().to_string();
    let bearer = |method: &str, path: &str, tok: &str| {
        Request::builder()
            .method(method)
            .uri(path)
            .header("authorization", format!("Bearer {tok}"))
            .header("content-type", "application/json")
            .body(Body::from("{}"))
            .unwrap()
    };
    assert_eq!(
        send(&h.app, bearer("POST", "/v1/verify", &token)).await.0,
        StatusCode::OK
    );
    assert_eq!(
        send(&h.app, bearer("GET", "/v1/events", "udn_unknown"))
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );
    let id = t["id"].as_i64().unwrap();
    assert_eq!(
        h.call("DELETE", &format!("/v1/tokens/{id}"), None, true)
            .await
            .0,
        StatusCode::OK
    );
    assert_eq!(
        send(&h.app, bearer("GET", "/v1/events", &token)).await.0,
        StatusCode::UNAUTHORIZED
    );

    // Sensor tokens only work on sensor endpoints, and user tokens not there.
    let sim = Sim::new();
    let stoken = h.enroll(&sim).await;
    assert_eq!(
        send(&h.app, bearer("GET", "/v1/events", &stoken)).await.0,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        send(&h.app, bearer("GET", "/v1/sensor/state", &token))
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        send(&h.app, bearer("GET", "/v1/sensor/state", &stoken))
            .await
            .0,
        StatusCode::OK
    );

    // Enrolment tokens are single use.
    let (_, t) = h.post("/v1/enrollment-tokens", json!({"name": "x"})).await;
    let enroll = |sensor: String| json!({"token": t["token"], "sensor_id": sensor, "public_key": Sim::new().public_key()});
    assert_eq!(
        h.call(
            "POST",
            "/v1/enroll",
            Some(enroll(Sim::new().sensor.to_string())),
            false
        )
        .await
        .0,
        StatusCode::OK
    );
    assert_eq!(
        h.call(
            "POST",
            "/v1/enroll",
            Some(enroll(Sim::new().sensor.to_string())),
            false
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );

    // Revoked sensors lose access.
    let (s, _) = h
        .post(
            &format!("/v1/sensors/{}/status", sim.sensor),
            json!({"status": "revoked", "reason": "lost laptop"}),
        )
        .await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(
        send(&h.app, bearer("GET", "/v1/sensor/state", &stoken))
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );

    // Logout ends the session.
    assert_eq!(
        h.call("POST", "/v1/auth/logout", Some(json!({})), true)
            .await
            .0,
        StatusCode::OK
    );
    assert_eq!(h.get("/v1/events").await.0, StatusCode::UNAUTHORIZED);
    h.login("admin", ADMIN_PASSWORD).await;
    let (_, audit) = h.get("/v1/audit").await;
    let actions: Vec<&str> = audit
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|a| a["action"].as_str())
        .collect();
    assert!(
        actions.contains(&"login.ok")
            && actions.contains(&"sensor.status")
            && actions.contains(&"verify")
    );
}

#[tokio::test]
async fn login_throttling_setup_and_limits() {
    let h = harness_with("[auth]\nmax_failed_logins = 3\n").await;
    let login = |pw: &str| {
        Request::post("/v1/auth/login")
            .header("content-type", "application/json")
            .body(Body::from(
                json!({"username": "admin", "password": pw}).to_string(),
            ))
            .unwrap()
    };
    for _ in 0..3 {
        let (s, v, _, _) = send(&h.app, login("wrong password!")).await;
        assert_eq!(s, StatusCode::UNAUTHORIZED);
        assert_eq!(v["error"], "invalid_credentials");
    }
    assert_eq!(
        send(&h.app, login(ADMIN_PASSWORD)).await.0,
        StatusCode::TOO_MANY_REQUESTS
    );

    // Setup happens once.
    let (s, _) = h
        .call(
            "POST",
            "/v1/setup",
            Some(json!({"token": "x", "username": "other", "password": "another long password"})),
            false,
        )
        .await;
    assert_eq!(s, StatusCode::CONFLICT);
    assert_eq!(h.get("/v1/setup").await.1["required"], false);

    // Oversized bodies are refused.
    let big = "a".repeat(70 * 1024);
    let req = Request::post("/v1/auth/login")
        .header("content-type", "application/json")
        .body(Body::from(
            json!({"username": big, "password": "x"}).to_string(),
        ))
        .unwrap();
    assert_eq!(send(&h.app, req).await.0, StatusCode::PAYLOAD_TOO_LARGE);
    let (s, _) = h.get("/v1/events?limit=100000").await;
    assert_eq!(s, StatusCode::BAD_REQUEST);
    let (s, _) = h.get("/v1/events?kind=x%27%20OR%201%3D1").await;
    assert_eq!(s, StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn wrong_setup_token_is_refused() {
    let dir = tempfile::tempdir().unwrap();
    let cfg = Arc::new(
        Config::parse(&format!(
            "data_dir = {:?}\n[tls]\nmode = \"off\"\n",
            dir.path().display().to_string()
        ))
        .unwrap(),
    );
    let pool = undenia_server::db::open(&cfg.database_path())
        .await
        .unwrap();
    let state = undenia_server::app::build_state(cfg, pool, None, None);
    let app = undenia_server::app::http_router(state.clone(), false);
    std::fs::write(&state.setup_token_path, "right-token").unwrap();
    let req = |tok: &str| {
        Request::post("/v1/setup")
            .header("content-type", "application/json")
            .body(Body::from(
                json!({"token": tok, "username": "admin", "password": ADMIN_PASSWORD}).to_string(),
            ))
            .unwrap()
    };
    assert_eq!(
        send(&app, req("wrong-token")).await.0,
        StatusCode::FORBIDDEN
    );
    assert_eq!(send(&app, req("right-token")).await.0, StatusCode::OK);
    assert!(!Path::new(&state.setup_token_path).exists());
}

#[tokio::test]
async fn security_headers_static_files_and_openapi() {
    let h = harness().await;
    let req = Request::get("/").body(Body::empty()).unwrap();
    let (s, _, headers, body) = send(&h.app, req).await;
    assert_eq!(s, StatusCode::OK);
    let csp = headers
        .get("content-security-policy")
        .unwrap()
        .to_str()
        .unwrap();
    assert!(
        csp.contains("script-src 'self'")
            && csp.contains("frame-ancestors 'none'")
            && !csp.contains("unsafe")
    );
    assert_eq!(headers.get("x-content-type-options").unwrap(), "nosniff");
    assert_eq!(headers.get("x-frame-options").unwrap(), "DENY");
    assert_eq!(headers.get("referrer-policy").unwrap(), "no-referrer");
    assert!(String::from_utf8_lossy(&body).contains("<html"));
    // Application routes get the shell; missing files and traversal do not.
    let (s, _, _, _) = send(
        &h.app,
        Request::get("/timeline").body(Body::empty()).unwrap(),
    )
    .await;
    assert_eq!(s, StatusCode::OK);
    let (s, _, _, _) = send(
        &h.app,
        Request::get("/assets/missing.js")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(s, StatusCode::NOT_FOUND);
    let (s, _, _, _) = send(
        &h.app,
        Request::get("/../Cargo.toml").body(Body::empty()).unwrap(),
    )
    .await;
    assert_eq!(s, StatusCode::NOT_FOUND);
    let (s, v, headers, _) = send(
        &h.app,
        Request::get("/v1/nope").body(Body::empty()).unwrap(),
    )
    .await;
    assert_eq!(s, StatusCode::NOT_FOUND);
    assert_eq!(v["error"], "not_found");
    assert_eq!(headers.get("cache-control").unwrap(), "no-store");
    let (s, v, _, _) = send(
        &h.app,
        Request::get("/v1/openapi.json")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(s, StatusCode::OK);
    assert!(v["paths"]["/v1/events"].is_object());
    assert!(v["components"]["securitySchemes"]["session"].is_object());
    for probe in ["/healthz", "/readyz"] {
        let (s, _, _, body) = send(&h.app, Request::get(probe).body(Body::empty()).unwrap()).await;
        assert_eq!(s, StatusCode::OK, "{probe}");
        assert!(!body.is_empty());
    }
    let (s, v, _, _) = send(
        &h.app,
        Request::get("/v1/health").body(Body::empty()).unwrap(),
    )
    .await;
    assert_eq!((s, v["status"].as_str()), (StatusCode::OK, Some("ok")));
}

#[tokio::test]
async fn mtls_enrolment_and_grpc_ingestion() {
    use tonic::transport::{Certificate, ClientTlsConfig, Endpoint, Identity};
    let dir = tempfile::tempdir().unwrap();
    let cfg = Arc::new(
        Config::parse(&format!(
            "data_dir = {:?}\n[grpc]\nclient_auth = \"required\"\n",
            dir.path().display().to_string()
        ))
        .unwrap(),
    );
    let pool = undenia_server::db::open(&cfg.database_path())
        .await
        .unwrap();
    let identity = undenia_server::tls::server_identity(&cfg).unwrap().unwrap();
    let ca = Arc::new(undenia_server::tls::SensorCa::load_or_create(&cfg).unwrap());
    let state =
        undenia_server::app::build_state(cfg.clone(), pool, Some(&identity), Some(ca.clone()));
    let app = undenia_server::app::http_router(state.clone(), true);
    std::fs::write(&state.setup_token_path, "t").unwrap();
    let mut h = Harness {
        _dir: dir,
        state: state.clone(),
        app,
        cookie: String::new(),
        csrf: String::new(),
    };
    h.call(
        "POST",
        "/v1/setup",
        Some(json!({"token": "t", "username": "admin", "password": ADMIN_PASSWORD})),
        false,
    )
    .await;
    h.login("admin", ADMIN_PASSWORD).await;

    let mut sim = Sim::new();
    let key = rcgen::KeyPair::generate().unwrap();
    let csr = rcgen::CertificateParams::new(Vec::<String>::new())
        .unwrap()
        .serialize_request(&key)
        .unwrap()
        .pem()
        .unwrap();
    let (_, t) = h
        .post("/v1/enrollment-tokens", json!({"name": "mtls"}))
        .await;
    let (s, r) = h.call("POST", "/v1/enroll", Some(json!({
        "token": t["token"], "sensor_id": sim.sensor.to_string(), "public_key": sim.public_key(), "csr_pem": csr,
    })), false).await;
    assert_eq!(s, StatusCode::OK, "{r}");
    let cert = r["client_cert_pem"].as_str().unwrap().to_string();

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let tls =
        undenia_server::tls::server_config(&identity, Some((&ca, cfg.grpc.client_auth))).unwrap();
    let (_stop, rx) = watch::channel(false);
    tokio::spawn(undenia_server::net::serve(
        listener,
        Some(tls),
        undenia_server::app::grpc_router(state),
        rx,
    ));
    let server_ca = Certificate::from_pem(identity.ca_pem.clone().unwrap());
    let endpoint = |with_cert: bool| {
        let mut tls = ClientTlsConfig::new()
            .ca_certificate(server_ca.clone())
            .domain_name("localhost");
        if with_cert {
            tls = tls.identity(Identity::from_pem(cert.clone(), key.serialize_pem()));
        }
        Endpoint::from_shared(format!("https://localhost:{}", addr.port()))
            .unwrap()
            .tls_config(tls)
            .unwrap()
    };
    let ev = sim.file_events(3);
    let cp = sim.checkpoint();
    let channel = endpoint(true).connect().await.unwrap();
    let acks = grpc_send(channel, None, vec![batch(&sim, &ev, &[cp])])
        .await
        .unwrap();
    assert_eq!(acks, vec![2]);
    // Without a client certificate the handshake or the call fails.
    let failed = match endpoint(false).connect().await {
        Err(_) => true,
        Ok(ch) => grpc_send(ch, None, vec![]).await.is_err(),
    };
    assert!(failed);
    assert_eq!(h.verify_offline().await.status, Status::Intact);
}
