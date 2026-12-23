// SPDX-License-Identifier: Apache-2.0

//! Codex CLI's OpenTelemetry export through the real gateway (#140).
//!
//! Fixtures: `tests/fixtures/otlp/codex/<version>/`, the OTLP/JSON trace and
//! log requests that Codex 0.170.0 and 0.179.0 exported during the
//! end-to-end session of `integrations/codex/e2e/run.py` (two shell
//! commands, a stdio MCP tool, a Streamable HTTP MCP tool, a tool the
//! gateway's policy denies), content replaced by `e2e/fixtures.py`.
//!
//! Each tool call must become exactly one declared `mcp.call` /
//! `mcp.result` pair, with the server, tool and outcome Codex reported and
//! the documented hashes of the arguments and output of its
//! `codex.tool_result` log record, whatever the order in which the two
//! exports arrive; nothing of the log records is kept.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::path::{Path, PathBuf};

use common::{start_gateway, GatewayOptions, TestGateway};
use serde_json::{json, Value};
use undenia_format::{Event, Kind, Status};
use undenia_gateway::util::sha256_b64;

const VERSIONS: &[&str] = &["0.170.0", "0.179.0"];

/// `(call_id, server, tool, success)` of the session's tool calls.
const TOOLS: &[(&str, &str, &str, bool)] = &[
    ("call_e2e_0", "codex:local", "exec_command", true),
    ("call_e2e_1", "codex:local", "exec_command", true),
    ("call_e2e_2", "records", "lookup", true),
    ("call_e2e_3", "docs", "search", true),
    ("call_e2e_4", "records", "drop_table", false),
];

fn client() -> reqwest::Client {
    reqwest::Client::builder().no_proxy().build().unwrap()
}

fn dir(version: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/otlp/codex")
        .join(version)
}

fn files(version: &str, signal: &str) -> Vec<PathBuf> {
    let mut v: Vec<_> = std::fs::read_dir(dir(version))
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| {
            p.file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n.starts_with(signal) && n.ends_with(".json"))
        })
        .collect();
    v.sort();
    assert!(!v.is_empty(), "no {signal} fixtures for Codex {version}");
    v
}

async fn post(gw: &TestGateway, signal: &str, token: &str, file: &Path) {
    let r = client()
        .post(gw.url(&format!("/v1/otlp/{signal}")))
        .bearer_auth(token)
        .header("content-type", "application/json")
        .body(std::fs::read(file).unwrap())
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200, "{}", file.display());
    let body: Value = r.json().await.unwrap();
    assert!(
        body.get("partialSuccess").is_none(),
        "{}: {body}",
        file.display()
    );
}

fn str_attr<'a>(attrs: &'a [Value], key: &str) -> Option<&'a str> {
    attrs
        .iter()
        .find(|kv| kv["key"] == key)
        .and_then(|kv| kv["value"]["stringValue"].as_str())
}

/// The receiver's documented hashes (design 0002, "Codex CLI") of the
/// `codex.tool_result` log records of a version: `call_id` ->
/// `(args_sha256, result_sha256)`.
fn documented_hashes(version: &str) -> Vec<(String, String, String)> {
    let mut out = Vec::new();
    for f in files(version, "logs") {
        let doc: Value = serde_json::from_slice(&std::fs::read(&f).unwrap()).unwrap();
        for rl in doc["resourceLogs"].as_array().unwrap() {
            for sl in rl["scopeLogs"].as_array().unwrap() {
                for rec in sl["logRecords"].as_array().unwrap() {
                    let attrs = rec["attributes"].as_array().unwrap();
                    if str_attr(attrs, "event.name") != Some("codex.tool_result") {
                        continue;
                    }
                    let hash = |key: &str| {
                        let record = json!({
                            "name": "codex.tool_result",
                            "attributes": {key: str_attr(attrs, key).unwrap()},
                            "body": null,
                        });
                        let digest = sha256_b64(&undenia_format::jcs::to_vec(&record));
                        let folded = json!({"span": null, "logs": [digest]});
                        sha256_b64(&undenia_format::jcs::to_vec(&folded))
                    };
                    out.push((
                        str_attr(attrs, "call_id").unwrap().to_owned(),
                        hash("arguments"),
                        hash("output"),
                    ));
                }
            }
        }
    }
    out
}

#[test]
fn fixtures_hold_no_content() {
    for v in VERSIONS {
        for signal in ["traces", "logs"] {
            for f in files(v, signal) {
                let text = std::fs::read_to_string(&f).unwrap();
                for mark in ["MARK", "salary", "/home/", "/root", "/tmp/", "Bearer"] {
                    assert!(!text.contains(mark), "{mark} in {}", f.display());
                }
            }
        }
        assert_eq!(documented_hashes(v).len(), TOOLS.len(), "{v}");
    }
}

#[tokio::test]
async fn codex_tool_calls_become_verified_evidence() {
    let gw = start_gateway(GatewayOptions::default()).await;
    for (i, v) in VERSIONS.iter().enumerate() {
        let token = gw.token(&format!("codex-{v}"), 600);
        let (traces, logs) = (files(v, "traces"), files(v, "logs"));
        // Both arrival orders: log records first (buffered until their
        // span comes), or spans first (held until their records come).
        if i % 2 == 0 {
            for f in &logs {
                post(&gw, "logs", &token, f).await;
            }
            for f in &traces {
                post(&gw, "traces", &token, f).await;
            }
        } else {
            for f in &traces {
                post(&gw, "traces", &token, f).await;
            }
            for f in &logs {
                post(&gw, "logs", &token, f).await;
            }
        }
    }
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);

    let all = serde_json::to_string(&events.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    assert!(!all.contains("<content"), "log record content in the chain");

    for v in VERSIONS {
        let agent = format!("codex-{v}");
        let mine: Vec<&Event> = events
            .iter()
            .filter(|e| e.agent.id == agent && e.data["source"] == "declared")
            .collect();
        // Nothing but the tool calls: Codex's other spans and records
        // (model-call spans, MCP plumbing, prompts, API requests) give no
        // event.
        assert_eq!(mine.len(), 2 * TOOLS.len(), "{v}");
        let hashes = documented_hashes(v);
        for (call_id, server, tool, ok) in TOOLS {
            let of = |k: Kind| -> Vec<&&Event> {
                mine.iter()
                    .filter(|e| e.kind == k && e.data["call_id"] == *call_id)
                    .collect()
            };
            let (calls, results) = (of(Kind::McpCall), of(Kind::McpResult));
            assert_eq!((calls.len(), results.len()), (1, 1), "{v} {call_id}");
            let (call, result) = (&calls[0].data, &results[0].data);
            let (_, args, output) = hashes.iter().find(|h| h.0 == *call_id).unwrap();
            for d in [call, result] {
                assert_eq!(d["convention"], "codex", "{v} {call_id}");
                assert_eq!(d["server"], *server, "{v} {call_id}");
                assert_eq!(d["tool"], *tool, "{v} {call_id}");
                assert_eq!(d["via"]["name"], "codex_exec", "{v} {call_id}");
                assert_eq!(d["via"]["version"], *v, "{v} {call_id}");
                assert_eq!(d["declared_agent_id"], "codex_exec", "{v} {call_id}");
                assert_eq!(d["args_sha256"], args.as_str(), "{v} {call_id}");
                assert_eq!(d["args_log_records"], 1, "{v} {call_id}");
                assert!(d.get("args_missing").is_none(), "{v} {call_id}");
                assert!(d["conversation_id"].is_string(), "{v} {call_id}");
                let origin = if server.contains(':') {
                    "builtin"
                } else {
                    "mcp"
                };
                assert_eq!(d["tool_type"], origin, "{v} {call_id}");
            }
            assert_eq!(result["result_sha256"], output.as_str(), "{v} {call_id}");
            assert_eq!(result["result_log_records"], 1, "{v} {call_id}");
            assert!(result.get("result_truncated").is_none(), "{v} {call_id}");
            if *ok {
                assert_eq!(result["status"], "ok", "{v} {call_id}");
                assert!(result.get("error").is_none(), "{v} {call_id}");
            } else {
                assert_eq!(result["status"], "error", "{v} {call_id}");
                assert_eq!(result["error"], "tool_failed", "{v} {call_id}");
            }
        }
    }
}

#[tokio::test]
async fn codex_spans_without_logs_keep_their_names_and_outcomes() {
    // Traces only (no log export configured): the pairs are still there,
    // their content hashes marked missing once the wait is over.
    let gw = start_gateway(GatewayOptions {
        extra: "otlp:\n  logs_wait_ms: 50\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("codex-traces-only", 600);
    for f in files("0.179.0", "traces") {
        post(&gw, "traces", &token, &f).await;
    }
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let mine: Vec<&Event> = events
        .iter()
        .filter(|e| e.agent.id == "codex-traces-only" && e.data["source"] == "declared")
        .collect();
    assert_eq!(mine.len(), 2 * TOOLS.len());
    for e in &mine {
        assert_eq!(e.data["args_missing"], true);
        if e.kind == Kind::McpResult {
            assert_eq!(e.data["result_missing"], true);
            assert!(e.data["status"].is_string());
        }
    }
}
