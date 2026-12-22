// SPDX-License-Identifier: Apache-2.0

//! OTLP receiver against what agent frameworks really emit (#111, phase 2b
//! of design 0002): OTLP requests captured from LangGraph, CrewAI, the
//! OpenAI Agents SDK, Strands Agents and Microsoft Agent Framework, each
//! running a one-tool agent against a fake model provider
//! (`tests/otlp/capture/`, content scrubbed), are replayed through the real
//! gateway. The exported chain must verify, and each framework must give
//! the expected model and tool calls, attribution, claimed agent and hashes,
//! with no content in clear.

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

/// What each captured framework must give.
struct Expect {
    /// Fixture directory under `tests/fixtures/otlp/`.
    dir: &'static str,
    /// Value of `data.convention`.
    convention: &'static str,
    /// Value of `data.provider` on the model calls.
    provider: &'static str,
    /// Claimed agent (`data.declared_agent_id`).
    agent: &'static str,
    /// `data.declared_agent_name`, when the spans carry one.
    agent_name: Option<&'static str>,
    /// Whether the tool span carries the model's tool call id (else the
    /// receiver uses the span id).
    tool_call_id: bool,
}

/// Every app runs one agent: two model calls (the first asks for the tool,
/// the second answers) and one call of the `lookup_invoice` tool.
const FRAMEWORKS: &[Expect] = &[
    Expect {
        dir: "langgraph",
        convention: "openinference",
        provider: "openai",
        // OpenInference's LangChain instrumentation names no agent.
        agent: "langgraph-app",
        agent_name: None,
        tool_call_id: false,
    },
    Expect {
        dir: "crewai",
        convention: "openinference",
        provider: "openai",
        // `graph.node.id` of the AGENT span (the agent's role).
        agent: "invoice_agent",
        agent_name: Some("invoice_agent"),
        tool_call_id: false,
    },
    Expect {
        dir: "openai-agents",
        convention: "openinference",
        provider: "openai",
        agent: "invoice_agent",
        agent_name: Some("invoice_agent"),
        tool_call_id: false,
    },
    Expect {
        dir: "strands",
        convention: "gen_ai",
        // Strands names itself, not the model provider.
        provider: "strands-agents",
        agent: "invoice_agent",
        agent_name: Some("invoice_agent"),
        tool_call_id: true,
    },
    Expect {
        dir: "strands-latest",
        convention: "gen_ai",
        provider: "strands-agents",
        agent: "invoice_agent",
        agent_name: Some("invoice_agent"),
        tool_call_id: true,
    },
    Expect {
        dir: "agent-framework",
        convention: "gen_ai",
        provider: "openai",
        agent: "invoice-agent-1",
        agent_name: Some("invoice_agent"),
        tool_call_id: true,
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

fn kinds(events: &[&Event]) -> BTreeMap<&'static str, usize> {
    let mut m = BTreeMap::new();
    for e in events {
        let k = match e.kind {
            Kind::LlmRequest => "llm.request",
            Kind::LlmResponse => "llm.response",
            Kind::McpCall => "mcp.call",
            Kind::McpResult => "mcp.result",
            _ => "other",
        };
        *m.entry(k).or_default() += 1;
    }
    m
}

/// A SHA-256 in unpadded base64url (SPEC §3), not the hash of nothing.
fn is_sha256_b64(v: &Value) -> bool {
    let empty = undenia_gateway::util::sha256_b64(b"");
    v.as_str().is_some_and(|s| {
        s.len() == 43
            && s != empty
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    })
}

#[test]
fn fixtures_are_content_free_and_decode() {
    for fw in FRAMEWORKS {
        for f in fixtures(fw.dir) {
            let raw = std::fs::read(&f).unwrap();
            let text = String::from_utf8_lossy(&raw);
            for mark in ["CANARY-", "fixture-key", "/home/", "/root/", "/Users/"] {
                assert!(!text.contains(mark), "{mark} in {}", f.display());
            }
            let req = ExportTraceServiceRequest::decode(raw.as_slice()).unwrap();
            assert!(!req.resource_spans.is_empty(), "{}", f.display());
        }
        let attrs = base().join(fw.dir).join("attributes.json");
        let summary: Value = serde_json::from_slice(&std::fs::read(&attrs).unwrap()).unwrap();
        assert!(
            summary.as_object().is_some_and(|o| !o.is_empty()),
            "{}",
            attrs.display()
        );
        let versions = base().join(fw.dir).join("versions.json");
        let v: Value = serde_json::from_slice(&std::fs::read(&versions).unwrap()).unwrap();
        assert!(v["opentelemetry-sdk"].is_string(), "{}", versions.display());
    }
}

#[tokio::test]
async fn captured_frameworks_become_verified_evidence() {
    let gw = start_gateway(GatewayOptions::default()).await;
    for fw in FRAMEWORKS {
        let token = gw.token(&format!("fw-{}", fw.dir), 600);
        for f in fixtures(fw.dir) {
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
        "invoice total",
    ] {
        assert!(!all.contains(mark), "{mark} leaked into the chain");
    }

    for fw in FRAMEWORKS {
        let src = fw.dir;
        let attributed = format!("fw-{src}");
        let mine: Vec<&Event> = events
            .iter()
            .filter(|e| e.agent.id == attributed && e.data["source"] == "declared")
            .collect();
        let expected: BTreeMap<_, _> = [
            ("llm.request", 2),
            ("llm.response", 2),
            ("mcp.call", 1),
            ("mcp.result", 1),
        ]
        .into_iter()
        .collect();
        assert_eq!(kinds(&mine), expected, "{src}");

        for e in &mine {
            // Attribution is the token; the spans' agent is only claimed.
            assert_eq!(e.agent.id, attributed, "{src}");
            assert_eq!(e.data["declared_agent_id"], fw.agent, "{src}");
            match fw.agent_name {
                Some(n) => assert_eq!(e.data["declared_agent_name"], n, "{src}"),
                None => assert!(e.data.get("declared_agent_name").is_none(), "{src}"),
            }
            assert_eq!(e.data["convention"], fw.convention, "{src}");
            assert!(e.data["via"]["name"].is_string(), "{src}");
            assert_eq!(e.data["trace_id"].as_str().unwrap().len(), 32, "{src}");
            assert!(e.data["otel_scope"]["name"].is_string(), "{src}");
        }

        // Model calls: provider, model, tokens and both bodies hashed.
        let responses: Vec<_> = mine
            .iter()
            .filter(|e| e.kind == Kind::LlmResponse)
            .collect();
        for e in mine.iter().filter(|e| e.kind.as_str().starts_with("llm.")) {
            assert_eq!(e.data["provider"], fw.provider, "{src}");
            assert_eq!(e.data["model"], "gpt-e2e", "{src}");
            assert_eq!(e.data["operation"], "chat", "{src}");
            assert!(is_sha256_b64(&e.data["body_sha256"]), "{src}: {:?}", e.data);
            assert!(e.data.get("body_missing").is_none(), "{src}: {:?}", e.data);
        }
        let tin: u64 = responses
            .iter()
            .map(|e| e.data["tokens_in"].as_u64().unwrap())
            .sum();
        let tout: u64 = responses
            .iter()
            .map(|e| e.data["tokens_out"].as_u64().unwrap())
            .sum();
        assert_eq!((tin, tout), (15 + 11, 6 + 3), "{src}");

        // Each request has its response.
        let ids = |k: Kind, member: &str| {
            let mut v: Vec<String> = mine
                .iter()
                .filter(|e| e.kind == k)
                .map(|e| e.data[member].to_string())
                .collect();
            v.sort();
            v
        };
        assert_eq!(
            ids(Kind::LlmRequest, "request_id"),
            ids(Kind::LlmResponse, "request_id"),
            "{src}"
        );

        // The tool call: local tool, arguments and result hashed.
        let call = mine.iter().find(|e| e.kind == Kind::McpCall).unwrap();
        let result = mine.iter().find(|e| e.kind == Kind::McpResult).unwrap();
        assert_eq!(call.data["call_id"], result.data["call_id"], "{src}");
        for e in [call, result] {
            assert_eq!(e.data["tool"], "lookup_invoice", "{src}");
            assert_eq!(
                e.data["server"],
                format!("{}:local", e.data["via"]["name"].as_str().unwrap()),
                "{src}"
            );
        }
        let call_id = call.data["call_id"].as_str().unwrap();
        if fw.tool_call_id {
            assert_eq!(call_id, "call_fake_1", "{src}");
        } else {
            assert_eq!(call_id, call.data["span_id"].as_str().unwrap(), "{src}");
        }
        assert!(is_sha256_b64(&call.data["args_sha256"]), "{src}");
        assert!(
            call.data.get("args_missing").is_none(),
            "{src}: {:?}",
            call.data
        );
        assert!(is_sha256_b64(&result.data["result_sha256"]), "{src}");
        assert!(
            result.data.get("result_missing").is_none(),
            "{src}: {:?}",
            result.data
        );
        assert!(result.data.get("error").is_none(), "{src}");
    }
}
