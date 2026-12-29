// SPDX-License-Identifier: Apache-2.0

//! OTLP receiver against OpenLLMetry (Traceloop SDK, #77, design 0029):
//! requests captured from OpenLLMetry's OpenAI, Anthropic, LangChain and MCP
//! instrumentations (`tests/otlp/capture/`, group `openllmetry`, content
//! scrubbed) are replayed through the real gateway. Each app runs four
//! cases inside `@agent(name="invoice_agent")`: a model call asking for the
//! `lookup_invoice` tool, the tool call and the answer; the same streamed;
//! a failed model call; a failed tool call.
//!
//! The expectations pin today's mapping, gaps included (design 0029,
//! "Gaps"): OpenLLMetry's `@tool` spans keep the tool's input and output in
//! `traceloop.entity.input` / `traceloop.entity.output`, which the GenAI
//! table does not read (`args_missing` / `result_missing`), and the MCP
//! instrumentation's tool spans are not recognized. A receiver change that
//! closes a gap updates `tool_calls` / `tool_content` in `CAPTURES` here.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use common::{start_gateway, GatewayOptions};
use prost::Message;
use serde_json::Value;
use undenia_format::{Event, Kind, Status};
use undenia_gateway::otlp::proto::{ExportTraceServiceRequest, ExportTraceServiceResponse};

const PATH: &str = "/v1/otlp/traces";

/// What each capture must give.
struct Expect {
    /// Fixture directory under `tests/fixtures/otlp/`.
    dir: &'static str,
    /// `data.provider` of the model calls.
    provider: &'static str,
    /// Model calls (one of them failed).
    model_calls: usize,
    /// Tool calls the receiver records (one of them failed).
    tool_calls: usize,
    /// Whether the tool calls' arguments and results are hashed.
    tool_content: bool,
    /// Whether every event claims `invoice_agent` (else LangGraph's run ids).
    stable_agent: bool,
}

const CAPTURES: &[Expect] = &[
    // Current conventions (`gen_ai.input.messages`...) and `@tool` spans.
    Expect {
        dir: "openllmetry-openai",
        provider: "openai",
        model_calls: 7,
        tool_calls: 3,
        tool_content: false,
        stable_agent: true,
    },
    // Oldest supported release.
    Expect {
        dir: "openllmetry-openai-0.56",
        provider: "openai",
        model_calls: 7,
        tool_calls: 3,
        tool_content: false,
        stable_agent: true,
    },
    // Before 0.55: flattened `gen_ai.prompt.N.*` attributes (mapped), and
    // `@tool` spans without `gen_ai.tool.name` (not recognized).
    Expect {
        dir: "openllmetry-openai-legacy",
        provider: "openai",
        model_calls: 7,
        tool_calls: 0,
        tool_content: false,
        stable_agent: true,
    },
    Expect {
        dir: "openllmetry-anthropic",
        provider: "anthropic",
        model_calls: 7,
        tool_calls: 3,
        tool_content: false,
        stable_agent: true,
    },
    // LangGraph: `gen_ai.tool.call.arguments` / `result` on tool spans; the
    // failed tool call ends the run (6 model calls); the agent id is the
    // run's id.
    Expect {
        dir: "openllmetry-langchain",
        provider: "openai",
        model_calls: 6,
        tool_calls: 3,
        tool_content: true,
        stable_agent: false,
    },
    // MCP tool spans have no `gen_ai.tool.name`: not recognized.
    Expect {
        dir: "openllmetry-mcp",
        provider: "openai",
        model_calls: 7,
        tool_calls: 0,
        tool_content: false,
        stable_agent: true,
    },
    // mcp 2.x: OpenLLMetry's MCP instrumentation does not start; the MCP
    // SDK's own client spans name the tool in the span name only.
    Expect {
        dir: "openllmetry-mcp2",
        provider: "openai",
        model_calls: 7,
        tool_calls: 0,
        tool_content: false,
        stable_agent: true,
    },
];

fn client() -> reqwest::Client {
    reqwest::Client::builder().no_proxy().build().unwrap()
}

fn base() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/otlp")
}

fn fixtures(dir: &str) -> Vec<PathBuf> {
    let mut v: Vec<_> = std::fs::read_dir(base().join(dir))
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| p.extension().is_some_and(|x| x == "pb"))
        .collect();
    v.sort();
    assert!(!v.is_empty(), "no fixtures in {dir}");
    v
}

fn count(events: &[&Event], kind: Kind) -> usize {
    events.iter().filter(|e| e.kind == kind).count()
}

/// A SHA-256 in unpadded base64url (SPEC §3), not the hash of nothing.
fn is_content_hash(v: &Value) -> bool {
    let empty = undenia_gateway::util::sha256_b64(b"");
    v.as_str().is_some_and(|s| s.len() == 43 && s != empty)
}

#[test]
fn every_openllmetry_capture_is_replayed() {
    let mut on_disk: Vec<String> = std::fs::read_dir(base())
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .filter(|n| n.starts_with("openllmetry-"))
        .collect();
    on_disk.sort();
    let mut listed: Vec<String> = CAPTURES.iter().map(|c| c.dir.to_owned()).collect();
    listed.sort();
    assert_eq!(on_disk, listed);
    for c in CAPTURES {
        for f in fixtures(c.dir) {
            let raw = std::fs::read(&f).unwrap();
            let text = String::from_utf8_lossy(&raw);
            for mark in ["CANARY-", "fixture-key", "/home/", "/root/", "/Users/"] {
                assert!(!text.contains(mark), "{mark} in {}", f.display());
            }
            ExportTraceServiceRequest::decode(raw.as_slice()).unwrap();
        }
        let v: Value = serde_json::from_slice(
            &std::fs::read(base().join(c.dir).join("versions.json")).unwrap(),
        )
        .unwrap();
        assert!(v["traceloop-sdk"].is_string(), "{}", c.dir);
    }
}

#[tokio::test]
async fn openllmetry_captures_become_verified_evidence() {
    let gw = start_gateway(GatewayOptions::default()).await;
    for c in CAPTURES {
        let token = gw.token(c.dir, 600);
        for f in fixtures(c.dir) {
            let r = client()
                .post(gw.url(PATH))
                .bearer_auth(&token)
                .header("content-type", "application/x-protobuf")
                .body(std::fs::read(&f).unwrap())
                .send()
                .await
                .unwrap();
            assert_eq!(r.status(), 200, "{}", f.display());
            let resp = ExportTraceServiceResponse::decode(r.bytes().await.unwrap()).unwrap();
            assert!(resp.partial_success.is_none(), "{}", f.display());
        }
    }
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);

    let all = serde_json::to_string(&events.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    for mark in [
        "MARK",
        "scrubbed-key",
        "customer owe",
        "be terse",
        "ledger offline",
    ] {
        assert!(!all.contains(mark), "{mark} leaked into the chain");
    }

    for c in CAPTURES {
        let src = c.dir;
        let mine: Vec<&Event> = events
            .iter()
            .filter(|e| e.agent.id == src && e.data["source"] == "declared")
            .collect();
        assert_eq!(count(&mine, Kind::LlmRequest), c.model_calls, "{src}");
        assert_eq!(count(&mine, Kind::LlmResponse), c.model_calls, "{src}");
        assert_eq!(count(&mine, Kind::McpCall), c.tool_calls, "{src}");
        assert_eq!(count(&mine, Kind::McpResult), c.tool_calls, "{src}");

        let mut claimed: BTreeMap<String, usize> = BTreeMap::new();
        for e in &mine {
            assert_eq!(e.data["convention"], "gen_ai", "{src}");
            *claimed
                .entry(e.data["declared_agent_id"].as_str().unwrap().to_owned())
                .or_default() += 1;
        }
        if c.stable_agent {
            assert_eq!(claimed.len(), 1, "{src}: {claimed:?}");
            assert_eq!(claimed.get("invoice_agent"), Some(&mine.len()), "{src}");
        } else {
            // One run id per LangGraph run, the service name for the bare
            // failed model call.
            assert_eq!(claimed.len(), 4, "{src}: {claimed:?}");
            assert_eq!(claimed.get("openllmetry-langchain-app"), Some(&2), "{src}");
        }

        // Model calls: provider, both bodies hashed, the failure recorded.
        for e in mine.iter().filter(|e| e.kind == Kind::LlmRequest) {
            assert_eq!(e.data["provider"], c.provider, "{src}");
            assert!(
                is_content_hash(&e.data["body_sha256"]),
                "{src}: {:?}",
                e.data
            );
        }
        let responses: Vec<_> = mine
            .iter()
            .filter(|e| e.kind == Kind::LlmResponse)
            .collect();
        let failed: Vec<_> = responses
            .iter()
            .filter(|e| e.data.get("error").is_some())
            .collect();
        assert_eq!(failed.len(), 1, "{src}");
        assert_eq!(failed[0].data["body_missing"], true, "{src}");
        assert!(failed[0].data["error_message_sha256"].is_string(), "{src}");
        for e in responses.iter().filter(|e| e.data.get("error").is_none()) {
            assert!(
                is_content_hash(&e.data["body_sha256"]),
                "{src}: {:?}",
                e.data
            );
            assert!(e.data["tokens_in"].as_u64().unwrap() > 0, "{src}");
        }

        // Tool calls.
        let calls: Vec<_> = mine.iter().filter(|e| e.kind == Kind::McpCall).collect();
        let results: Vec<_> = mine.iter().filter(|e| e.kind == Kind::McpResult).collect();
        for e in calls.iter().chain(results.iter()) {
            assert_eq!(e.data["tool"], "lookup_invoice", "{src}");
            let via = e.data["via"]["name"].as_str().unwrap();
            assert_eq!(e.data["server"], format!("{via}:local"), "{src}");
            // No OpenLLMetry tool span carries the model's tool call id.
            assert_eq!(e.data["call_id"], e.data["span_id"], "{src}");
        }
        if c.tool_calls > 0 {
            let errors = results
                .iter()
                .filter(|e| e.data.get("error").is_some())
                .count();
            assert_eq!(errors, 1, "{src}");
        }
        for e in &calls {
            assert_eq!(
                e.data.get("args_missing").is_none(),
                c.tool_content,
                "{src}: {:?}",
                e.data
            );
        }
        for e in results.iter().filter(|e| e.data.get("error").is_none()) {
            assert_eq!(
                e.data.get("result_missing").is_none(),
                c.tool_content,
                "{src}: {:?}",
                e.data
            );
        }
    }
}
