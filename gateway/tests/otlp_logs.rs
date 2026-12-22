// SPDX-License-Identifier: Apache-2.0

//! OTLP logs through the real gateway (#112): GenAI content sent as log
//! events is hashed at reception and folded into the `llm.*` / `mcp.*`
//! events of its span, whatever the arrival order; nothing of it is stored;
//! memory stays bounded under load.
//!
//! Fixtures: `tests/fixtures/otlp/python-openai-v2-logs/` (traces) and
//! `tests/fixtures/otlp-logs/python-openai-v2-logs/` (logs), captured from
//! OpenTelemetry Python's OpenAI instrumentation with its default
//! conventions (content in log events) by `tests/otlp/capture/`.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::path::{Path, PathBuf};
use std::time::Duration;

use common::{start_gateway, GatewayOptions, TestGateway};
use prost::Message;
use serde_json::{json, Value};
use undenia_format::{Event, Kind, Status};
use undenia_gateway::otlp::proto::{
    AnyValue, ExportLogsServiceRequest, ExportTraceServiceRequest, KeyValue, LogRecord,
    ResourceLogs, ResourceSpans, ScopeLogs, ScopeSpans, Span,
};

const SRC: &str = "python-openai-v2-logs";

fn client() -> reqwest::Client {
    reqwest::Client::builder().no_proxy().build().unwrap()
}

fn files(dir: &str) -> Vec<PathBuf> {
    let base = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(dir);
    let mut v: Vec<_> = std::fs::read_dir(&base)
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| p.extension().is_some_and(|x| x == "pb"))
        .collect();
    v.sort();
    assert!(!v.is_empty(), "no fixtures in {}", base.display());
    v
}

fn trace_bodies() -> Vec<Vec<u8>> {
    files(&format!("otlp/{SRC}"))
        .iter()
        .map(|f| std::fs::read(f).unwrap())
        .collect()
}

fn logs_bodies() -> Vec<Vec<u8>> {
    files(&format!("otlp-logs/{SRC}"))
        .iter()
        .map(|f| std::fs::read(f).unwrap())
        .collect()
}

async fn post(gw: &TestGateway, path: &str, token: &str, ct: &str, body: Vec<u8>) -> Value {
    let r = client()
        .post(gw.url(path))
        .bearer_auth(token)
        .header("content-type", ct)
        .body(body)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200, "{path}");
    if ct == "application/json" {
        r.json().await.unwrap()
    } else {
        let b = r.bytes().await.unwrap();
        json!({"len": b.len()})
    }
}

async fn send_logs(gw: &TestGateway, token: &str, body: Vec<u8>) {
    let v = post(gw, "/v1/otlp/logs", token, "application/x-protobuf", body).await;
    assert_eq!(v["len"], 0, "no partial success");
}

async fn send_traces(gw: &TestGateway, token: &str, body: Vec<u8>) {
    let v = post(gw, "/v1/otlp/traces", token, "application/x-protobuf", body).await;
    assert_eq!(v["len"], 0, "no partial success");
}

fn mine<'a>(events: &'a [Event], agent: &str) -> Vec<&'a Event> {
    events
        .iter()
        .filter(|e| e.agent.id == agent && e.data["source"] == "declared")
        .collect()
}

fn sha(v: &Value) -> String {
    undenia_gateway::util::sha256_b64(&undenia_format::jcs::to_vec(v))
}

/// Checks the evidence of one replay of the fixture.
fn check_attached(events: &[&Event], src: &str) {
    let count = |k: Kind| events.iter().filter(|e| e.kind == k).count();
    assert_eq!(count(Kind::LlmRequest), 2, "{src}");
    assert_eq!(count(Kind::LlmResponse), 2, "{src}");
    assert_eq!(count(Kind::McpCall), 1, "{src}");
    for e in events
        .iter()
        .filter(|e| e.kind.as_str().starts_with("llm."))
    {
        // One user message per request, one choice per response.
        assert_eq!(e.data["body_log_records"], 1, "{src}: {:?}", e.data);
        assert!(e.data.get("body_missing").is_none(), "{src}");
    }
    // The tool's arguments: one `gen_ai.tool.message` record with known
    // attributes and body (scrubbed to MARK in the fixture), folded with
    // no span content. Recomputed from the documented form.
    let digest = sha(&json!({
        "name": "gen_ai.tool.message",
        "attributes": {"gen_ai.system": "openai"},
        "body": {"content": "{\"query\": \"MARK\"}", "id": "call_logs_1"},
    }));
    let call = events.iter().find(|e| e.kind == Kind::McpCall).unwrap();
    assert_eq!(
        call.data["args_sha256"],
        sha(&json!({"span": null, "logs": [digest]})),
        "{src}"
    );
    assert_eq!(call.data["args_log_records"], 1);
    let result = events.iter().find(|e| e.kind == Kind::McpResult).unwrap();
    assert_eq!(result.data["result_missing"], true);
    let text = serde_json::to_string(&events.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    assert!(!text.contains("MARK"), "{src}: content leaked");
}

#[tokio::test]
async fn log_events_are_hashed_and_attached() {
    let gw = start_gateway(GatewayOptions::default()).await;
    // Logs first (the usual order: the log processor exports every second,
    // the span processor every five).
    let first = gw.token("logs-first", 600);
    for b in logs_bodies() {
        send_logs(&gw, &first, b).await;
    }
    for b in trace_bodies() {
        send_traces(&gw, &first, b).await;
    }
    // The same spans without logs, from another token: content missing.
    let none = gw.token("no-logs", 600);
    for b in trace_bodies() {
        send_traces(&gw, &none, b).await;
    }
    assert_eq!(gw.otlp.pending_logs(), (0, 0));
    let stats = &gw.otlp.stats;
    assert_eq!(
        stats
            .log_records_attached
            .load(std::sync::atomic::Ordering::Relaxed),
        5
    );
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    check_attached(&mine(&events, "logs-first"), "logs first");
    let bare = mine(&events, "no-logs");
    assert!(bare
        .iter()
        .filter(|e| e.kind.as_str().starts_with("llm."))
        .all(|e| e.data["body_missing"] == true && e.data.get("body_log_records").is_none()));
    // Another token's logs never attach to these spans.
    let a = mine(&events, "logs-first");
    for (x, y) in a.iter().zip(&bare) {
        if x.kind == Kind::LlmRequest && y.kind == Kind::LlmRequest {
            assert_ne!(x.data["body_sha256"], y.data["body_sha256"]);
        }
    }
}

fn activation_json() -> Vec<u8> {
    // One GenAI record for an unrelated span, in OTLP/JSON.
    serde_json::to_vec(&json!({"resourceLogs": [{"scopeLogs": [{"logRecords": [{
        "timeUnixNano": "1", "traceId": "0102030405060708090a0b0c0d0e0f10",
        "spanId": "0102030405060708", "eventName": "gen_ai.user.message",
        "body": {"kvlistValue": {"values": [{"key": "content", "value": {"stringValue": "x"}}]}}
    }]}]}]}))
    .unwrap()
}

#[tokio::test]
async fn spans_wait_for_late_log_records() {
    let gw = start_gateway(GatewayOptions {
        extra: "otlp:\n  logs_wait_ms: 600\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("late-logs", 600);
    // This token has not sent logs yet: its spans are not held.
    let quiet = gw.token("quiet", 600);
    for b in trace_bodies() {
        send_traces(&gw, &quiet, b).await;
    }
    assert_eq!(gw.otlp.pending_logs().1, 0);
    // Once a token sends logs, its content-less spans wait for theirs.
    let v = post(
        &gw,
        "/v1/otlp/logs",
        &token,
        "application/json",
        activation_json(),
    )
    .await;
    assert_eq!(v, json!({}));
    for b in trace_bodies() {
        send_traces(&gw, &token, b).await;
    }
    // Three spans lack content (two chat, one tool); invoke_agent gives none.
    assert_eq!(gw.otlp.pending_logs().1, 3);
    for b in logs_bodies() {
        send_logs(&gw, &token, b).await;
    }
    tokio::time::sleep(Duration::from_millis(1500)).await;
    assert_eq!(
        gw.otlp.pending_logs(),
        (1, 0),
        "only the unrelated record is left"
    );
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    check_attached(&mine(&events, "late-logs"), "logs after spans");
    assert!(mine(&events, "quiet")
        .iter()
        .filter(|e| e.kind.as_str().starts_with("llm."))
        .all(|e| e.data["body_missing"] == true));
}

#[tokio::test]
async fn held_spans_are_recorded_at_stop_and_retries_once() {
    let gw = start_gateway(GatewayOptions {
        extra: "otlp:\n  logs_wait_ms: 30000\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("held", 600);
    post(
        &gw,
        "/v1/otlp/logs",
        &token,
        "application/json",
        activation_json(),
    )
    .await;
    for b in trace_bodies() {
        send_traces(&gw, &token, b.clone()).await;
        // An exporter retry while the spans are held.
        send_traces(&gw, &token, b).await;
    }
    assert_eq!(gw.otlp.pending_logs().1, 3);
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let m = mine(&events, "held");
    assert_eq!(m.iter().filter(|e| e.kind == Kind::LlmRequest).count(), 2);
    assert_eq!(m.iter().filter(|e| e.kind == Kind::McpResult).count(), 1);
}

fn kv(k: &str, v: &str) -> KeyValue {
    KeyValue::new(k, AnyValue::string(v))
}

fn trace_id(i: u32) -> Vec<u8> {
    let mut t = vec![7u8; 16];
    t[..4].copy_from_slice(&i.to_be_bytes());
    t
}

fn span_id(i: u32) -> Vec<u8> {
    let mut s = vec![9u8; 8];
    s[..4].copy_from_slice(&i.to_be_bytes());
    s
}

#[tokio::test]
async fn memory_stays_bounded_under_load() {
    let gw = start_gateway(GatewayOptions {
        extra: "otlp:\n  logs_buffer: 100\n  max_held_spans: 5\n  logs_wait_ms: 60000\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("load", 600);
    // 2,000 GenAI log records for spans that never come.
    for batch in 0..20u32 {
        let records = (0..100u32)
            .map(|i| LogRecord {
                time_unix_nano: 1,
                observed_time_unix_nano: 0,
                body: Some(AnyValue::string("LOAD-SECRET")),
                attributes: vec![],
                trace_id: trace_id(batch * 100 + i),
                span_id: span_id(batch * 100 + i),
                event_name: "gen_ai.user.message".into(),
            })
            .collect();
        let req = ExportLogsServiceRequest {
            resource_logs: vec![ResourceLogs {
                resource: None,
                scope_logs: vec![ScopeLogs {
                    scope: None,
                    log_records: records,
                    schema_url: String::new(),
                }],
                schema_url: String::new(),
            }],
        };
        send_logs(&gw, &token, req.encode_to_vec()).await;
        assert!(gw.otlp.pending_logs().0 <= 100);
    }
    assert_eq!(gw.otlp.pending_logs().0, 100);
    // 50 content-less model-call spans: at most 5 held, the oldest recorded
    // as new ones come.
    for i in 0..50u32 {
        let span = Span {
            trace_id: trace_id(100_000 + i),
            span_id: span_id(100_000 + i),
            parent_span_id: vec![],
            name: "chat".into(),
            kind: 3,
            start_time_unix_nano: 1,
            end_time_unix_nano: 2,
            attributes: vec![
                kv("gen_ai.operation.name", "chat"),
                kv("gen_ai.request.model", "m"),
            ],
            events: vec![],
            status: None,
        };
        let req = ExportTraceServiceRequest {
            resource_spans: vec![ResourceSpans {
                resource: None,
                scope_spans: vec![ScopeSpans {
                    scope: None,
                    spans: vec![span],
                    schema_url: String::new(),
                }],
                schema_url: String::new(),
            }],
        };
        send_traces(&gw, &token, req.encode_to_vec()).await;
        assert!(gw.otlp.pending_logs().1 <= 5);
    }
    assert_eq!(gw.otlp.pending_logs().1, 5);
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let m = mine(&events, "load");
    assert_eq!(m.len(), 100, "every span recorded, none lost");
    let text = serde_json::to_string(&m.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    assert!(!text.contains("LOAD-SECRET"));
}

#[tokio::test]
async fn content_reject_refuses_log_records() {
    let gw = start_gateway(GatewayOptions {
        extra: "otlp:\n  content: reject\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("reject", 600);
    let v = post(
        &gw,
        "/v1/otlp/logs",
        &token,
        "application/json",
        activation_json(),
    )
    .await;
    assert_eq!(v["partialSuccess"]["rejectedLogRecords"], "1");
    // Protobuf answer carries the partial success too.
    let r = client()
        .post(gw.url("/v1/otlp/logs"))
        .bearer_auth(&token)
        .header("content-type", "application/x-protobuf")
        .body(logs_bodies().remove(0))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200);
    let resp =
        undenia_gateway::otlp::proto::ExportLogsServiceResponse::decode(r.bytes().await.unwrap())
            .unwrap();
    assert_eq!(resp.partial_success.unwrap().rejected_log_records, 5);
    // Unauthenticated and malformed requests.
    let r = client()
        .post(gw.url("/v1/otlp/logs"))
        .header("content-type", "application/x-protobuf")
        .body(Vec::new())
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    let r = client()
        .post(gw.url("/v1/otlp/logs"))
        .bearer_auth(&token)
        .header("content-type", "application/x-protobuf")
        .body(vec![0xff, 0xff])
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 400);
    let (report, _) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
}
