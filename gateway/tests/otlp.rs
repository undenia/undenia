// SPDX-License-Identifier: Apache-2.0

//! OTLP receiver through the real gateway: captured OTLP requests from real
//! instrumentations (`tests/fixtures/otlp/`, captured with
//! `integrations/otel/fixtures/capture.py`) are replayed, then the exported
//! chain is verified and the declared events checked.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::collections::BTreeMap;
use std::io::Write;
use std::path::{Path, PathBuf};

use common::{start_gateway, GatewayOptions, TestGateway};
use prost::Message;
use serde_json::{json, Value};
use undenia_format::{Event, Kind, Status};
use undenia_gateway::otlp::proto::{
    ExportTraceServiceRequest, ExportTraceServiceResponse, ResourceSpans, RpcStatus, ScopeSpans,
    Span,
};

const PATH: &str = "/v1/otlp/traces";

fn client() -> reqwest::Client {
    reqwest::Client::builder().no_proxy().build().unwrap()
}

fn fixtures(dir: &str) -> Vec<PathBuf> {
    let base = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/otlp")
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

fn gzip(b: &[u8]) -> Vec<u8> {
    let mut e = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    e.write_all(b).unwrap();
    e.finish().unwrap()
}

async fn send_pb(gw: &TestGateway, token: &str, body: Vec<u8>, gz: bool) -> reqwest::Response {
    let mut r = client()
        .post(gw.url(PATH))
        .bearer_auth(token)
        .header("content-type", "application/x-protobuf");
    let body = if gz {
        r = r.header("content-encoding", "gzip");
        gzip(&body)
    } else {
        body
    };
    r.body(body).send().await.unwrap()
}

async fn export_ok(r: reqwest::Response) -> ExportTraceServiceResponse {
    assert_eq!(r.status(), 200);
    assert_eq!(r.headers()["content-type"], "application/x-protobuf");
    ExportTraceServiceResponse::decode(r.bytes().await.unwrap()).unwrap()
}

fn declared<'a>(events: &'a [Event], agent: &str) -> Vec<&'a Event> {
    events
        .iter()
        .filter(|e| e.agent.id == agent && e.data["source"] == "declared")
        .collect()
}

fn kinds(events: &[&Event]) -> BTreeMap<String, usize> {
    let mut m = BTreeMap::new();
    for e in events {
        *m.entry(e.kind.as_str().to_owned()).or_default() += 1;
    }
    m
}

fn counts(llm: usize, tool: usize) -> BTreeMap<String, usize> {
    let mut m = BTreeMap::new();
    for (k, n) in [
        ("llm.request", llm),
        ("llm.response", llm),
        ("mcp.call", tool),
        ("mcp.result", tool),
    ] {
        if n > 0 {
            m.insert(k.to_owned(), n);
        }
    }
    m
}

/// Every fixture source, the number of model and tool calls it holds, and
/// the convention it is read with.
const SOURCES: &[(&str, usize, usize, &str)] = &[
    ("python-openai-v2-latest", 4, 2, "gen_ai"),
    ("python-openai-v2-default", 4, 2, "gen_ai"),
    ("pydantic-ai", 2, 1, "gen_ai"),
    ("openinference-openai", 2, 1, "openinference"),
    ("vercel-ai-legacy", 2, 1, "vercel_ai"),
    ("vercel-ai-genai", 2, 1, "gen_ai"),
];

#[tokio::test]
async fn captured_instrumentations_become_verified_evidence() {
    let gw = start_gateway(GatewayOptions::default()).await;
    for (i, (src, ..)) in SOURCES.iter().enumerate() {
        let token = gw.token(src, 600);
        for f in fixtures(src) {
            let r = send_pb(&gw, &token, std::fs::read(&f).unwrap(), i % 2 == 0).await;
            let resp = export_ok(r).await;
            assert!(resp.partial_success.is_none(), "{}", f.display());
        }
    }
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);

    let all = serde_json::to_string(&events.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    for mark in ["MARK", "alice", "fixture-key"] {
        assert!(!all.contains(mark), "{mark} leaked into the chain");
    }

    for (src, llm, tool, convention) in SOURCES {
        let mine = declared(&events, src);
        assert_eq!(kinds(&mine), counts(*llm, *tool), "{src}");
        for e in &mine {
            assert_eq!(e.data["convention"], *convention, "{src}");
            assert!(e.data["trace_id"].as_str().unwrap().len() == 32);
            assert!(e.data.get("via").is_some());
            assert!(e.data.get("declared_agent_id").is_some());
        }
        // Each request has its response, each call its result.
        for (a, b, id) in [
            (Kind::LlmRequest, Kind::LlmResponse, "request_id"),
            (Kind::McpCall, Kind::McpResult, "call_id"),
        ] {
            let ids = |k: &Kind| {
                let mut v: Vec<_> = mine
                    .iter()
                    .filter(|e| &e.kind == k)
                    .map(|e| e.data[id].clone())
                    .collect();
                v.sort_by_key(|x| x.to_string());
                v
            };
            assert_eq!(ids(&a), ids(&b), "{src}");
        }
    }

    // OpenTelemetry Python, latest GenAI conventions with content on spans.
    let latest = declared(&events, "python-openai-v2-latest");
    let chat: Vec<_> = latest
        .iter()
        .filter(|e| e.kind == Kind::LlmRequest && e.data["operation"] == "chat")
        .collect();
    assert_eq!(chat.len(), 3);
    assert!(chat.iter().all(|e| e.data.get("body_missing").is_none()));
    assert!(chat.iter().all(|e| e.data["semconv"] == "1.37.0"));
    let failed: Vec<_> = latest
        .iter()
        .filter(|e| e.kind == Kind::LlmResponse && e.data.get("error").is_some())
        .collect();
    assert_eq!(failed.len(), 1);
    assert_eq!(failed[0].data["model"], "always-fails");
    let tools: Vec<_> = latest
        .iter()
        .filter(|e| e.kind == Kind::McpResult)
        .collect();
    let charge = tools
        .iter()
        .find(|e| e.data["tool"] == "charge_card")
        .unwrap();
    assert_eq!(charge.data["error"], "TimeoutError");
    assert!(charge.data.get("error_message_sha256").is_some());
    let lookup = tools
        .iter()
        .find(|e| e.data["tool"] == "lookup_invoice")
        .unwrap();
    assert_eq!(lookup.data["server"], "fixture-app:local");
    assert_eq!(lookup.data["call_id"], "call_e2e_1");
    assert!(lookup.data.get("result_missing").is_none());
    // Exported one span per request: the invoke_agent span came last, so the
    // children fall back to service.name (documented limit).
    assert!(latest
        .iter()
        .all(|e| e.data["declared_agent_id"] == "fixture-app"));

    // Default (semconv 1.30) conventions: no content on spans.
    let default = declared(&events, "python-openai-v2-default");
    assert!(default
        .iter()
        .filter(|e| e.kind.as_str().starts_with("llm."))
        .all(|e| e.data["body_missing"] == true));

    // Pydantic AI: its own tool argument and result attributes are hashed.
    let pyd = declared(&events, "pydantic-ai");
    let call = pyd.iter().find(|e| e.kind == Kind::McpCall).unwrap();
    assert_eq!(call.data["tool"], "lookup_invoice");
    assert!(call.data.get("args_missing").is_none());
    assert!(pyd
        .iter()
        .all(|e| e.data["declared_agent_id"] == "invoice_agent"));
    assert!(pyd
        .iter()
        .filter(|e| e.kind.as_str().starts_with("llm."))
        .all(|e| e.data["provider"] == "openai"));

    // OpenInference.
    let oi = declared(&events, "openinference-openai");
    let ops: Vec<_> = oi
        .iter()
        .filter(|e| e.kind == Kind::LlmResponse)
        .map(|e| e.data["operation"].as_str().unwrap())
        .collect();
    assert_eq!(ops, ["chat", "embeddings"]);
    assert!(oi
        .iter()
        .filter(|e| e.kind == Kind::LlmResponse)
        .all(|e| e.data["tokens_in"].as_u64().unwrap() > 0));

    // Vercel AI SDK, both integrations.
    for src in ["vercel-ai-legacy", "vercel-ai-genai"] {
        let v = declared(&events, src);
        let resp: Vec<_> = v.iter().filter(|e| e.kind == Kind::LlmResponse).collect();
        assert_eq!(
            resp.iter()
                .map(|e| e.data["tokens_out"].as_u64().unwrap())
                .sum::<u64>(),
            9,
            "{src}"
        );
        assert!(
            v.iter().any(|e| e.data["tool"] == "lookup_invoice"),
            "{src}"
        );
    }
    assert!(declared(&events, "vercel-ai-legacy")
        .iter()
        .all(|e| e.data["declared_agent_id"] == "invoice-bot"));
}

fn merged(src: &str) -> ExportTraceServiceRequest {
    let mut out = ExportTraceServiceRequest::default();
    for f in fixtures(src) {
        let r = ExportTraceServiceRequest::decode(std::fs::read(f).unwrap().as_slice()).unwrap();
        out.resource_spans.extend(r.resource_spans);
    }
    out
}

#[tokio::test]
async fn one_batch_names_the_agent_and_retries_are_recorded_once() {
    let gw = start_gateway(GatewayOptions::default()).await;
    let token = gw.token("batch-app", 600);
    let body = merged("python-openai-v2-latest").encode_to_vec();
    export_ok(send_pb(&gw, &token, body.clone(), true).await).await;
    // The exporter retries the same batch (for example after a timeout).
    export_ok(send_pb(&gw, &token, body, false).await).await;
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let mine = declared(&events, "batch-app");
    assert_eq!(kinds(&mine), counts(4, 2));
    assert!(mine
        .iter()
        .all(|e| e.data["declared_agent_id"] == "asst-e2e-007"
            && e.data["declared_agent_name"] == "Invoice agent"));
}

fn json_request() -> Value {
    let attr = |k: &str, v: Value| json!({"key": k, "value": v});
    json!({"resourceSpans": [{
        "resource": {"attributes": [attr("service.name", json!({"stringValue": "json-app"}))]},
        "scopeSpans": [{
            "scope": {"name": "manual", "version": "1"},
            "schemaUrl": "https://opentelemetry.io/schemas/1.38.0",
            "spans": [
                {
                    "traceId": "5b8efff798038103d269b633813fc60c",
                    "spanId": "eee19b7ec3c1b174", "parentSpanId": "eee19b7ec3c1b173",
                    "name": "chat gpt-4o", "kind": 3,
                    "startTimeUnixNano": "1765000000000000000", "endTimeUnixNano": "1765000001000000000",
                    "attributes": [
                        attr("gen_ai.operation.name", json!({"stringValue": "chat"})),
                        attr("gen_ai.provider.name", json!({"stringValue": "openai"})),
                        attr("gen_ai.request.model", json!({"stringValue": "gpt-4o"})),
                        attr("gen_ai.usage.input_tokens", json!({"intValue": "12"})),
                        attr("gen_ai.usage.output_tokens", json!({"intValue": 3})),
                        attr("gen_ai.input.messages", json!({"arrayValue": {"values": [
                            {"kvlistValue": {"values": [
                                attr("role", json!({"stringValue": "user"})),
                                attr("content", json!({"stringValue": "JSON-PROMPT-SECRET"}))]}}]}})),
                    ],
                    "status": {"code": 2, "message": "JSON-STATUS-SECRET"}
                },
                {
                    "traceId": "5b8efff798038103d269b633813fc60c",
                    "spanId": "eee19b7ec3c1b173",
                    "name": "invoke_agent", "kind": 1,
                    "attributes": [
                        attr("gen_ai.operation.name", json!({"stringValue": "invoke_agent"})),
                        attr("gen_ai.agent.name", json!({"stringValue": "json-agent"})),
                    ]
                },
                {"traceId": "00000000000000000000000000000000", "spanId": "eee19b7ec3c1b175", "name": "bad"}
            ]
        }]
    }]})
}

#[tokio::test]
async fn json_encoding_with_partial_success() {
    let gw = start_gateway(GatewayOptions::default()).await;
    let token = gw.token("json-app", 600);
    let body = gzip(&serde_json::to_vec(&json_request()).unwrap());
    let r = client()
        .post(gw.url(PATH))
        .bearer_auth(&token)
        .header("content-type", "application/json")
        .header("content-encoding", "gzip")
        .body(body)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200);
    assert_eq!(r.headers()["content-type"], "application/json");
    let v: Value = r.json().await.unwrap();
    assert_eq!(v["partialSuccess"]["rejectedSpans"], "1");
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let mine = declared(&events, "json-app");
    assert_eq!(kinds(&mine), counts(1, 0));
    let resp = mine.iter().find(|e| e.kind == Kind::LlmResponse).unwrap();
    assert_eq!(resp.data["declared_agent_id"], "json-agent");
    assert_eq!(resp.data["tokens_in"], 12);
    assert_eq!(resp.data["tokens_out"], 3);
    assert_eq!(resp.data["error"], "error");
    assert_eq!(resp.data["semconv"], "1.38.0");
    let text = serde_json::to_string(&mine.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    assert!(!text.contains("SECRET"));
}

#[tokio::test]
async fn refusals_follow_otlp() {
    let opts = GatewayOptions {
        extra: "otlp:\n  max_body_bytes: 4096\n  max_decompressed_bytes: 8192\n  max_spans_per_request: 3\n  spans_per_minute: 5\n",
        ..GatewayOptions::default()
    };
    let gw = start_gateway(opts).await;
    let token = gw.token("refused-app", 600);
    let c = client();
    let one = fixtures("python-openai-v2-latest").remove(0);
    let one = std::fs::read(one).unwrap();

    // No token: refused before anything is decoded.
    let r = c
        .post(gw.url(PATH))
        .header("content-type", "application/x-protobuf")
        .body(one.clone())
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);

    let r = c
        .post(gw.url(PATH))
        .bearer_auth(&token)
        .header("content-type", "text/plain")
        .body("x")
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 415);

    let r = c
        .post(gw.url(PATH))
        .bearer_auth(&token)
        .header("content-type", "application/x-protobuf")
        .header("content-encoding", "br")
        .body(one.clone())
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 415);

    let r = send_pb(&gw, &token, vec![0u8; 5000], false).await;
    assert_eq!(r.status(), 413);
    let r = send_pb(&gw, &token, vec![b'x'; 9000], true).await;
    assert_eq!(r.status(), 413);

    let r = send_pb(&gw, &token, vec![0xff, 0xff, 0xff], false).await;
    assert_eq!(r.status(), 400);
    let st = RpcStatus::decode(r.bytes().await.unwrap()).unwrap();
    assert_eq!(st.code, 3);

    let four = ExportTraceServiceRequest {
        resource_spans: vec![ResourceSpans {
            scope_spans: vec![ScopeSpans {
                spans: vec![Span::default(); 4],
                ..Default::default()
            }],
            ..Default::default()
        }],
    };
    let r = send_pb(&gw, &token, four.encode_to_vec(), false).await;
    assert_eq!(r.status(), 400);

    // Budget: 5 spans per minute.
    for _ in 0..5 {
        export_ok(send_pb(&gw, &token, one.clone(), false).await).await;
    }
    let r = send_pb(&gw, &token, one.clone(), false).await;
    assert_eq!(r.status(), 429);
    assert!(r.headers().contains_key("retry-after"));
    // Another agent has its own budget.
    let other = gw.token("other-app", 600);
    export_ok(send_pb(&gw, &other, one, false).await).await;

    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    // The same span sent five times is recorded once per agent.
    assert_eq!(kinds(&declared(&events, "refused-app")), counts(1, 0));
    assert_eq!(kinds(&declared(&events, "other-app")), counts(1, 0));
}

#[tokio::test]
async fn reject_policy_and_disabled_receiver() {
    let gw = start_gateway(GatewayOptions {
        extra: "otlp:\n  content: reject\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("strict-app", 600);
    for src in ["python-openai-v2-latest", "python-openai-v2-default"] {
        let resp = export_ok(send_pb(&gw, &token, merged(src).encode_to_vec(), false).await).await;
        let rejected = resp.partial_success.map(|p| p.rejected_spans).unwrap_or(0);
        if src.ends_with("latest") {
            // Three chat spans and two tool spans carry content.
            assert_eq!(rejected, 5, "{src}");
        } else {
            // Tool spans carry arguments (written by hand in the app).
            assert_eq!(rejected, 2, "{src}");
        }
    }
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let mine = declared(&events, "strict-app");
    assert!(mine
        .iter()
        .all(|e| e.data.get("body_missing") == Some(&json!(true))));

    let gw = start_gateway(GatewayOptions {
        extra: "otlp:\n  enabled: false\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("off-app", 600);
    let r = send_pb(&gw, &token, merged("pydantic-ai").encode_to_vec(), false).await;
    assert_eq!(r.status(), 404);
    let (report, _) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
}

/// A Gemini CLI trace as its OTLP/HTTP exporter sends it (JSON), with
/// `telemetry.traces` on and `logPrompts` off: names, ids and counts only.
fn gemini_cli_request() -> Value {
    let attr = |k: &str, v: &str| json!({"key": k, "value": {"stringValue": v}});
    let trace = "6a8efff798038103d269b633813fc60c";
    let span = |id: &str, parent: &str, op: &str, extra: Vec<Value>| {
        let mut attributes = vec![
            attr("gen_ai.operation.name", op),
            attr("gen_ai.agent.name", "gemini-cli"),
            attr("gen_ai.conversation.id", "session-7"),
        ];
        attributes.extend(extra);
        json!({"traceId": trace, "spanId": id, "parentSpanId": parent, "name": op, "kind": 1,
               "startTimeUnixNano": "1765000000000000000", "endTimeUnixNano": "1765000001000000000",
               "attributes": attributes, "status": {"code": 1}})
    };
    let tool = |id: &str, name: &str, call: &str| {
        span(
            id,
            "aaa19b7ec3c1b100",
            "tool_call",
            vec![
                attr("gen_ai.tool.name", name),
                attr("gen_ai.tool.call_id", call),
                attr("gen_ai.tool.description", "GEMINI-DESCRIPTION-SECRET"),
            ],
        )
    };
    json!({"resourceSpans": [{
        "resource": {"attributes": [
            attr("service.name", "gemini-cli"),
            attr("service.version", "v22.19.0"),
            attr("process.command_args", "GEMINI-PROMPT-SECRET")]},
        "scopeSpans": [{
            "scope": {"name": "gemini-cli", "version": "v1"},
            "spans": [
                span("aaa19b7ec3c1b100", "", "schedule_tool_calls", vec![]),
                tool("aaa19b7ec3c1b101", "run_shell_command", "call-1"),
                tool("aaa19b7ec3c1b102", "write_file", "call-2"),
                tool("aaa19b7ec3c1b103", "mcp_records_lookup", "call-3"),
                span("aaa19b7ec3c1b104", "", "llm_call", vec![
                    attr("gen_ai.request.model", "gemini-2.5-pro"),
                    attr("gen_ai.system_instructions", "GEMINI-SYSTEM-SECRET"),
                    json!({"key": "gen_ai.usage.input_tokens", "value": {"intValue": "41"}}),
                    json!({"key": "gen_ai.usage.output_tokens", "value": {"intValue": "5"}}),
                ]),
            ]
        }]
    }]})
}

#[tokio::test]
async fn base_path_layout_metrics_and_gemini_cli() {
    let gw = start_gateway(GatewayOptions::default()).await;
    let token = gw.token("gemini-alice", 600);
    let c = client();
    let post = |path: &'static str, ct: &'static str, body: Vec<u8>, auth: bool| {
        let mut r = c.post(gw.url(path)).header("content-type", ct);
        if auth {
            r = r.bearer_auth(&token);
        }
        r.body(body).send()
    };
    let json_ct = "application/json";
    let pb = "application/x-protobuf";
    // `<base>/v1/traces` with `/v1/otlp` as the base (Gemini CLI over HTTP).
    let body = serde_json::to_vec(&gemini_cli_request()).unwrap();
    let r = post("/v1/otlp/v1/traces", json_ct, body.clone(), true)
        .await
        .unwrap();
    assert_eq!(r.status(), 200);
    assert_eq!(r.json::<Value>().await.unwrap(), json!({}));
    let r = post("/v1/otlp/v1/logs", json_ct, b"{}".to_vec(), true)
        .await
        .unwrap();
    assert_eq!(r.status(), 200);
    // Metrics: accepted and dropped, never decoded; still behind the token,
    // the content type and the size limit.
    for path in ["/v1/otlp/metrics", "/v1/otlp/v1/metrics"] {
        let r = post(path, json_ct, b"{\"resourceMetrics\":[]}".to_vec(), true)
            .await
            .unwrap();
        assert_eq!(r.status(), 200, "{path}");
        assert_eq!(r.json::<Value>().await.unwrap(), json!({}));
        let r = post(path, pb, vec![0xff, 0xff], true).await.unwrap();
        assert_eq!(r.status(), 200, "{path}");
        assert!(r.bytes().await.unwrap().is_empty());
        let r = post(path, pb, vec![], false).await.unwrap();
        assert_eq!(r.status(), 401, "{path}");
        let r = post(path, "text/plain", vec![], true).await.unwrap();
        assert_eq!(r.status(), 415, "{path}");
        let r = post(path, pb, vec![0; 5 << 20], true).await.unwrap();
        assert_eq!(r.status(), 413, "{path}");
    }
    // A retry through the other path layout is recorded once.
    let r = post("/v1/otlp/traces", json_ct, body, true).await.unwrap();
    assert_eq!(r.status(), 200);

    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let mine = declared(&events, "gemini-alice");
    assert_eq!(kinds(&mine), counts(1, 2));
    let tools: Vec<_> = mine
        .iter()
        .filter(|e| e.kind == Kind::McpCall)
        .map(|e| (e.data["tool"].clone(), e.data["call_id"].clone()))
        .collect();
    assert_eq!(
        tools,
        vec![
            (json!("run_shell_command"), json!("call-1")),
            (json!("write_file"), json!("call-2"))
        ]
    );
    for e in &mine {
        assert_eq!(e.data["via"]["name"], "gemini-cli");
        assert_eq!(e.data["convention"], "gemini_cli");
        assert_eq!(e.data["declared_agent_id"], "gemini-cli");
        if e.kind.as_str().starts_with("mcp.") {
            assert_eq!(e.data["server"], "gemini-cli:local");
        }
    }
    let resp = mine.iter().find(|e| e.kind == Kind::LlmResponse).unwrap();
    assert_eq!(resp.data["model"], "gemini-2.5-pro");
    assert_eq!(resp.data["provider"], "gemini");
    assert_eq!(resp.data["tokens_in"], 41);
    assert_eq!(resp.data["tokens_out"], 5);
    let text = serde_json::to_string(&mine.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    assert!(!text.contains("SECRET"));
}
