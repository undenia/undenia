// SPDX-License-Identifier: Apache-2.0

//! Evidence reaches a community-server-like HTTP endpoint, retries after
//! failures, and the received lines verify.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::extract::State;
use axum::routing::post;
use axum::Router;
use bytes::Bytes;
use common::*;
use http::{HeaderMap, StatusCode};
use undenia_format::{verify_export, Status, TrustedKeys, VerifyOptions};

#[derive(Clone)]
struct Ingest {
    token: String,
    received: Arc<Mutex<Vec<u8>>>,
    fail_first: Arc<Mutex<u32>>,
}

async fn ingest(State(s): State<Ingest>, headers: HeaderMap, body: Bytes) -> StatusCode {
    let expected = format!("Bearer {}", s.token);
    if headers.get("authorization").and_then(|v| v.to_str().ok()) != Some(expected.as_str()) {
        return StatusCode::UNAUTHORIZED;
    }
    assert_eq!(headers.get("content-type").unwrap(), "application/x-ndjson");
    {
        let mut f = s.fail_first.lock().unwrap();
        if *f > 0 {
            *f -= 1;
            return StatusCode::SERVICE_UNAVAILABLE;
        }
    }
    s.received.lock().unwrap().extend_from_slice(&body);
    StatusCode::ACCEPTED
}

#[tokio::test]
async fn http_sink_delivers_verifiable_lines() {
    let ingest_token = random_key("ing_");
    let state = Ingest {
        token: ingest_token.clone(),
        received: Arc::new(Mutex::new(Vec::new())),
        fail_first: Arc::new(Mutex::new(1)),
    };
    let app = Router::new()
        .route("/api/v1/ingest", post(ingest))
        .with_state(state.clone());
    let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = l.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(l, app).await.unwrap() });

    let tdir = tempfile::tempdir().unwrap();
    let tfile = tdir.path().join("ingest");
    std::fs::write(&tfile, &ingest_token).unwrap();
    let extra = format!(
        "sink:\n  kind: http\n  url: http://{addr}/api/v1/ingest\n  token: {{ file: {} }}\n",
        tfile.display()
    );
    let gw = start_gateway(GatewayOptions {
        extra: &extra,
        ..Default::default()
    })
    .await;
    // Generate some traffic (the upstream is unreachable: still recorded).
    let token = gw.token("sink-agent", 600);
    let r = reqwest::Client::builder()
        .no_proxy()
        .build()
        .unwrap()
        .post(gw.url("/openai/v1/chat/completions"))
        .bearer_auth(&token)
        .body("{}")
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 502);
    tokio::time::sleep(Duration::from_millis(1500)).await;
    let sensor = gw.rec.sensor();
    let key = gw.rec.public_key();
    let (local, _) = gw.stop_and_verify().await;
    assert_eq!(local.status, Status::Intact);

    let received = state.received.lock().unwrap().clone();
    let mut keys = TrustedKeys::new();
    keys.insert(sensor, key);
    let report = verify_export(
        &received,
        VerifyOptions {
            trusted_keys: Some(keys),
            ..Default::default()
        },
    )
    .unwrap();
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let text = String::from_utf8(received).unwrap();
    assert!(text.contains("\"llm.request\""));
    assert!(text.contains("\"sensor.stopped\""));
}
