// SPDX-License-Identifier: Apache-2.0

//! Unit tests: one per mapping row, plus limits, encodings and property
//! tests (malformed input never panics, content never leaks).

use std::io::Write;

use proptest::prelude::*;
use serde_json::{json, Value};
use undenia_format::Kind;

use super::mapping::{self, content_hash, empty_hash, map_request, Mapped, Memory};
use super::proto::{
    any_value::Value as V, AnyValue, ArrayValue, ExportTraceServiceRequest, InstrumentationScope,
    KeyValue, KeyValueList, Resource, ResourceSpans, ScopeSpans, Span, SpanEvent, Status,
};
use super::tables::{self, Pattern};
use super::*;
use crate::util::sha256_b64;

const TRACE: [u8; 16] = [7; 16];
const AG: mapping::AgentKey = [1; 8];

fn sid(n: u8) -> Vec<u8> {
    vec![0, 0, 0, 0, 0, 0, 0, n]
}

fn s(v: &str) -> AnyValue {
    AnyValue::string(v)
}

fn kv(k: &str, v: AnyValue) -> KeyValue {
    KeyValue::new(k, v)
}

fn span(id: u8, parent: Option<u8>, attrs: Vec<KeyValue>) -> Span {
    Span {
        trace_id: TRACE.to_vec(),
        span_id: sid(id),
        parent_span_id: parent.map(sid).unwrap_or_default(),
        name: "span".into(),
        kind: 3,
        start_time_unix_nano: 1_765_000_000_000_000_000,
        end_time_unix_nano: 1_765_000_001_500_000_000,
        attributes: attrs,
        events: vec![],
        status: None,
    }
}

fn request(spans: Vec<Span>) -> ExportTraceServiceRequest {
    ExportTraceServiceRequest {
        resource_spans: vec![ResourceSpans {
            resource: Some(Resource {
                attributes: vec![
                    kv("service.name", s("billing-agent")),
                    kv("service.version", s("2.3.1")),
                    kv("host.name", s("secret-host")),
                ],
            }),
            scope_spans: vec![ScopeSpans {
                scope: Some(InstrumentationScope {
                    name: "opentelemetry.instrumentation.openai_v2".into(),
                    version: "2.1b0".into(),
                }),
                spans,
                schema_url: "https://opentelemetry.io/schemas/1.37.0".into(),
            }],
            schema_url: String::new(),
        }],
    }
}

fn map(spans: Vec<Span>) -> Mapped {
    map_request(
        &request(spans),
        &AG,
        ContentPolicy::Hash,
        &mut Memory::new(1000),
    )
}

fn events(m: &Mapped) -> Vec<(Kind, serde_json::Map<String, Value>)> {
    m.spans
        .iter()
        .flat_map(|s| s.events.iter().map(|e| (e.kind.clone(), e.data.clone())))
        .collect()
}

fn chat_attrs() -> Vec<KeyValue> {
    vec![
        kv("gen_ai.operation.name", s("chat")),
        kv("gen_ai.provider.name", s("openai")),
        kv("gen_ai.request.model", s("gpt-4o")),
        kv("gen_ai.response.model", s("gpt-4o-2024-08-06")),
        kv("gen_ai.response.id", s("chatcmpl-123")),
        kv("gen_ai.usage.input_tokens", AnyValue::int(12)),
        kv("gen_ai.usage.output_tokens", AnyValue::int(30)),
        kv("gen_ai.conversation.id", s("conv-1")),
        kv(
            "gen_ai.response.finish_reasons",
            AnyValue {
                value: Some(V::ArrayValue(ArrayValue {
                    values: vec![s("stop")],
                })),
            },
        ),
        kv(
            "gen_ai.input.messages",
            s(r#"[{"role":"user","parts":[{"type":"text","content":"PROMPT-SECRET"}]}]"#),
        ),
        kv("gen_ai.system_instructions", s("SYSTEM-SECRET")),
        kv(
            "gen_ai.output.messages",
            s(r#"[{"role":"assistant","parts":[{"type":"text","content":"ANSWER-SECRET"}]}]"#),
        ),
        kv("user.id", s("PERSONAL-ID")),
        kv("server.address", s("api.openai.com")),
    ]
}

fn assert_no_clear(m: &Mapped, needles: &[&str]) {
    let text = serde_json::to_string(&events(m)).unwrap();
    for n in needles {
        assert!(!text.contains(n), "{n} leaked: {text}");
    }
}

fn hash_of(v: Value) -> String {
    sha256_b64(&undenia_format::jcs::to_vec(&v))
}

#[test]
fn gen_ai_chat_gives_request_and_response() {
    let m = map(vec![span(1, None, chat_attrs())]);
    let ev = events(&m);
    assert_eq!(ev.len(), 2);
    let (k0, req) = &ev[0];
    let (k1, resp) = &ev[1];
    assert_eq!(*k0, Kind::LlmRequest);
    assert_eq!(*k1, Kind::LlmResponse);
    for d in [req, resp] {
        assert_eq!(d["source"], "declared");
        assert_eq!(d["provider"], "openai");
        assert_eq!(d["model"], "gpt-4o-2024-08-06");
        assert_eq!(d["request_model"], "gpt-4o");
        assert_eq!(d["request_id"], "0000000000000001");
        assert_eq!(d["response_id"], "chatcmpl-123");
        assert_eq!(d["operation"], "chat");
        assert_eq!(d["convention"], "gen_ai");
        assert_eq!(d["semconv"], "1.37.0");
        assert_eq!(d["trace_id"], "07".repeat(16));
        assert_eq!(d["span_id"], "0000000000000001");
        assert_eq!(d["conversation_id"], "conv-1");
        assert_eq!(d["started_at"], "2025-12-06T05:46:40.000000000Z");
        assert_eq!(d["ended_at"], "2025-12-06T05:46:41.500000000Z");
        assert_eq!(
            d["via"],
            json!({"name": "billing-agent", "version": "2.3.1"})
        );
        assert_eq!(
            d["otel_scope"],
            json!({"name": "opentelemetry.instrumentation.openai_v2", "version": "2.1b0"})
        );
        assert_eq!(d["declared_agent_id"], "billing-agent");
        assert_eq!(d["tokens_in"], 12);
        assert!(d.get("parent_span_id").is_none());
        assert!(undenia_format::json::check_value(&Value::Object(d.clone())).is_ok());
    }
    assert_eq!(req["tokens_out"], 0);
    assert_eq!(resp["tokens_out"], 30);
    assert_eq!(resp["finish_reasons"], json!(["stop"]));
    assert!(req.get("finish_reasons").is_none());
    let expected_req = hash_of(json!({"attributes": {
        "gen_ai.input.messages": r#"[{"role":"user","parts":[{"type":"text","content":"PROMPT-SECRET"}]}]"#,
        "gen_ai.system_instructions": "SYSTEM-SECRET"}, "events": []}));
    assert_eq!(req["body_sha256"], expected_req);
    let expected_resp = hash_of(json!({"attributes": {
        "gen_ai.output.messages": r#"[{"role":"assistant","parts":[{"type":"text","content":"ANSWER-SECRET"}]}]"#},
        "events": []}));
    assert_eq!(resp["body_sha256"], expected_resp);
    assert!(req.get("body_missing").is_none());
    assert_no_clear(
        &m,
        &["SECRET", "PERSONAL-ID", "secret-host", "api.openai.com"],
    );
}

#[test]
fn every_inference_operation_maps_to_llm_events() {
    for op in ["chat", "text_completion", "generate_content", "embeddings"] {
        let m = map(vec![span(
            1,
            None,
            vec![
                kv("gen_ai.operation.name", s(op)),
                kv("gen_ai.system", s("openai")),
            ],
        )]);
        let ev = events(&m);
        assert_eq!(ev.len(), 2, "{op}");
        assert_eq!(ev[0].1["operation"], op);
        assert_eq!(ev[0].1["provider"], "openai");
        assert_eq!(ev[0].1["model"], "unknown");
        assert_eq!(ev[0].1["body_missing"], true);
        assert_eq!(ev[0].1["body_sha256"], empty_hash());
    }
}

#[test]
fn context_operations_give_no_event() {
    for op in [
        "invoke_agent",
        "create_agent",
        "invoke_workflow",
        "plan",
        "retrieval",
        "agent_step",
    ] {
        let m = map(vec![span(
            1,
            None,
            vec![kv("gen_ai.operation.name", s(op))],
        )]);
        assert!(m.spans.is_empty(), "{op}");
        assert_eq!(m.ignored, 1);
    }
    let m = map(vec![span(1, None, vec![kv("http.method", s("GET"))])]);
    assert_eq!(m.ignored, 1);
}

#[test]
fn legacy_semconv_with_prompt_events() {
    let mut sp = span(
        1,
        None,
        vec![
            kv("gen_ai.system", s("anthropic")),
            kv("gen_ai.request.model", s("claude-3")),
            kv("gen_ai.usage.prompt_tokens", AnyValue::int(5)),
            kv("gen_ai.usage.completion_tokens", s("7")),
        ],
    );
    sp.events = vec![
        SpanEvent {
            time_unix_nano: 1,
            name: "gen_ai.content.prompt".into(),
            attributes: vec![kv("gen_ai.prompt", s("OLD-PROMPT"))],
        },
        SpanEvent {
            time_unix_nano: 2,
            name: "gen_ai.choice".into(),
            attributes: vec![
                kv("index", AnyValue::int(0)),
                kv("message", s("OLD-ANSWER")),
            ],
        },
        SpanEvent {
            time_unix_nano: 3,
            name: "unrelated".into(),
            attributes: vec![kv("x", s("OTHER"))],
        },
    ];
    let m = map(vec![sp]);
    let ev = events(&m);
    assert_eq!(ev.len(), 2);
    assert_eq!(ev[0].1["operation"], "chat");
    assert_eq!(ev[0].1["provider"], "anthropic");
    assert_eq!(ev[1].1["tokens_in"], 5);
    assert_eq!(ev[1].1["tokens_out"], 7);
    assert_eq!(
        ev[0].1["body_sha256"],
        hash_of(json!({"attributes": {}, "events": [
            {"name": "gen_ai.content.prompt", "attributes": {"gen_ai.prompt": "OLD-PROMPT"}}]}))
    );
    assert_eq!(
        ev[1].1["body_sha256"],
        hash_of(json!({"attributes": {}, "events": [
            {"name": "gen_ai.choice", "attributes": {"index": 0, "message": "OLD-ANSWER"}}]}))
    );
    assert_no_clear(&m, &["OLD-", "OTHER"]);
}

#[test]
fn inference_details_event_is_split_by_attribute() {
    let mut sp = span(1, None, vec![kv("gen_ai.operation.name", s("chat"))]);
    sp.events = vec![SpanEvent {
        time_unix_nano: 1,
        name: "gen_ai.client.inference.operation.details".into(),
        attributes: vec![
            kv("gen_ai.input.messages", s("IN")),
            kv("gen_ai.output.messages", s("OUT")),
        ],
    }];
    let ev = events(&map(vec![sp]));
    let name = "gen_ai.client.inference.operation.details";
    assert_eq!(
        ev[0].1["body_sha256"],
        hash_of(
            json!({"attributes": {}, "events": [{"name": name, "attributes": {"gen_ai.input.messages": "IN"}}]})
        )
    );
    assert_eq!(
        ev[1].1["body_sha256"],
        hash_of(
            json!({"attributes": {}, "events": [{"name": name, "attributes": {"gen_ai.output.messages": "OUT"}}]})
        )
    );
}

#[test]
fn openllmetry_flattened_prompts() {
    let m = map(vec![span(
        1,
        None,
        vec![
            kv("llm.request.type", s("completion")),
            kv("gen_ai.system", s("OpenAI")),
            kv("gen_ai.prompt.0.content", s("FLAT-PROMPT")),
            kv("gen_ai.completion.0.content", s("FLAT-ANSWER")),
        ],
    )]);
    let ev = events(&m);
    assert_eq!(ev[0].1["operation"], "text_completion");
    assert!(ev[0].1.get("body_missing").is_none());
    assert!(ev[1].1.get("body_missing").is_none());
    assert_no_clear(&m, &["FLAT-"]);
    for (t, op) in [("embedding", "embeddings"), ("chat", "chat")] {
        let ev = events(&map(vec![span(
            1,
            None,
            vec![kv("llm.request.type", s(t))],
        )]));
        assert_eq!(ev[0].1["operation"], op);
    }
    let m = map(vec![span(
        1,
        None,
        vec![kv("llm.request.type", s("rerank"))],
    )]);
    assert!(m.spans.is_empty());
    // Legacy span with a model but no operation.
    let ev = events(&map(vec![span(
        1,
        None,
        vec![
            kv("gen_ai.system", s("x")),
            kv("gen_ai.request.model", s("m")),
        ],
    )]));
    assert_eq!(ev[0].1["operation"], "chat");
}

fn tool_attrs() -> Vec<KeyValue> {
    vec![
        kv("gen_ai.operation.name", s("execute_tool")),
        kv("gen_ai.tool.name", s("get_weather")),
        kv("gen_ai.tool.call.id", s("call_abc")),
        kv("gen_ai.tool.type", s("function")),
        kv("gen_ai.tool.description", s("TOOL-DESCRIPTION")),
        kv(
            "gen_ai.tool.call.arguments",
            AnyValue {
                value: Some(V::KvlistValue(KeyValueList {
                    values: vec![kv("city", s("ARG-SECRET"))],
                })),
            },
        ),
        kv("gen_ai.tool.call.result", s("RESULT-SECRET")),
    ]
}

#[test]
fn execute_tool_gives_call_and_result() {
    let m = map(vec![span(2, None, tool_attrs())]);
    let ev = events(&m);
    assert_eq!(ev.len(), 2);
    assert_eq!(ev[0].0, Kind::McpCall);
    assert_eq!(ev[1].0, Kind::McpResult);
    for (_, d) in &ev {
        assert_eq!(d["server"], "billing-agent:local");
        assert_eq!(d["tool"], "get_weather");
        assert_eq!(d["call_id"], "call_abc");
        assert_eq!(d["tool_type"], "function");
        assert_eq!(
            d["args_sha256"],
            hash_of(
                json!({"attributes": {"gen_ai.tool.call.arguments": {"city": "ARG-SECRET"}}, "events": []})
            )
        );
    }
    assert!(ev[0].1.get("result_sha256").is_none());
    assert_eq!(
        ev[1].1["result_sha256"],
        hash_of(json!({"attributes": {"gen_ai.tool.call.result": "RESULT-SECRET"}, "events": []}))
    );
    assert_no_clear(&m, &["SECRET", "TOOL-DESCRIPTION"]);
    // Without arguments, result or call id.
    let ev = events(&map(vec![span(
        3,
        None,
        vec![kv("gen_ai.tool.name", s("t"))],
    )]));
    assert_eq!(ev[0].1["call_id"], "0000000000000003");
    assert_eq!(ev[0].1["args_missing"], true);
    assert_eq!(ev[1].1["result_missing"], true);
}

#[test]
fn strands_tool_events_are_arguments_and_result() {
    // Strands Agents, default conventions: the tool input is a
    // `gen_ai.tool.message` event, its output a `gen_ai.choice` event.
    let mut sp = span(
        2,
        None,
        vec![
            kv("gen_ai.operation.name", s("execute_tool")),
            kv("gen_ai.system", s("strands-agents")),
            kv("gen_ai.tool.name", s("lookup_invoice")),
            kv("gen_ai.tool.call.id", s("call_1")),
        ],
    );
    sp.events = vec![
        SpanEvent {
            time_unix_nano: 1,
            name: "gen_ai.tool.message".into(),
            attributes: vec![
                kv("role", s("tool")),
                kv("content", s("{\"query\": \"STRANDS-ARG\"}")),
                kv("id", s("call_1")),
            ],
        },
        SpanEvent {
            time_unix_nano: 2,
            name: "gen_ai.choice".into(),
            attributes: vec![kv("message", s("STRANDS-RESULT")), kv("id", s("call_1"))],
        },
    ];
    let m = map(vec![sp]);
    let ev = events(&m);
    assert_eq!(ev.len(), 2);
    assert_eq!(ev[0].1["call_id"], "call_1");
    assert_eq!(
        ev[0].1["args_sha256"],
        hash_of(
            json!({"attributes": {}, "events": [{"name": "gen_ai.tool.message",
            "attributes": {"role": "tool", "content": "{\"query\": \"STRANDS-ARG\"}", "id": "call_1"}}]})
        )
    );
    assert_eq!(
        ev[1].1["result_sha256"],
        hash_of(
            json!({"attributes": {}, "events": [{"name": "gen_ai.choice",
            "attributes": {"message": "STRANDS-RESULT", "id": "call_1"}}]})
        )
    );
    assert!(ev[0].1.get("args_missing").is_none());
    assert!(ev[1].1.get("result_missing").is_none());
    assert_no_clear(&m, &["STRANDS-"]);
}

fn details(time: u64, key: &str, value: &str) -> SpanEvent {
    SpanEvent {
        time_unix_nano: time,
        name: "gen_ai.client.inference.operation.details".into(),
        attributes: vec![kv(key, s(value))],
    }
}

fn strands_latest_tool(id: u8, extra: Vec<KeyValue>) -> Span {
    let mut attrs = vec![
        kv("gen_ai.operation.name", s("execute_tool")),
        kv("gen_ai.provider.name", s("strands-agents")),
        kv("gen_ai.tool.name", s("lookup_invoice")),
        kv("gen_ai.tool.call.id", s("call_1")),
    ];
    attrs.extend(extra);
    let mut sp = span(id, None, attrs);
    sp.events = vec![
        details(
            1,
            "gen_ai.input.messages",
            "[{\"role\":\"tool\",\"parts\":\"IN-SECRET\"}]",
        ),
        details(
            2,
            "gen_ai.output.messages",
            "[{\"role\":\"tool\",\"parts\":\"OUT-SECRET\"}]",
        ),
    ];
    sp
}

#[test]
fn strands_latest_tool_messages_are_the_fallback() {
    // Strands Python before 1.51, latest conventions: the tool input and
    // output only as messages in `operation.details` events (#150).
    let m = map(vec![strands_latest_tool(2, vec![])]);
    let ev = events(&m);
    assert_eq!(ev.len(), 2);
    let ev_in = json!({"attributes": {}, "events": [{"name": "gen_ai.client.inference.operation.details",
        "attributes": {"gen_ai.input.messages": "[{\"role\":\"tool\",\"parts\":\"IN-SECRET\"}]"}}]});
    let ev_out = json!({"attributes": {}, "events": [{"name": "gen_ai.client.inference.operation.details",
        "attributes": {"gen_ai.output.messages": "[{\"role\":\"tool\",\"parts\":\"OUT-SECRET\"}]"}}]});
    assert_eq!(ev[0].1["args_sha256"], hash_of(ev_in.clone()));
    assert_eq!(ev[1].1["result_sha256"], hash_of(ev_out));
    assert!(ev[0].1.get("args_missing").is_none());
    assert!(ev[1].1.get("result_missing").is_none());
    assert_no_clear(&m, &["SECRET"]);

    // 1.51 and later (and TypeScript): the tool's own attributes win and the
    // messages are not hashed with them; a failed call without result keeps
    // `result_missing` (no fallback once the arguments are there).
    let m = map(vec![strands_latest_tool(
        3,
        vec![kv("gen_ai.tool.call.arguments", s("ARG-SECRET"))],
    )]);
    let ev = events(&m);
    assert_eq!(
        ev[0].1["args_sha256"],
        hash_of(json!({"attributes": {"gen_ai.tool.call.arguments": "ARG-SECRET"}, "events": []}))
    );
    assert_eq!(ev[1].1["result_missing"], true);
    assert_eq!(ev[1].1["result_sha256"], empty_hash());

    // Messages as span attributes, input only.
    let sp = span(
        4,
        None,
        vec![
            kv("gen_ai.operation.name", s("execute_tool")),
            kv("gen_ai.tool.name", s("t")),
            kv("gen_ai.input.messages", s("IN-SECRET")),
        ],
    );
    let ev = events(&map(vec![sp]));
    assert_eq!(
        ev[0].1["args_sha256"],
        hash_of(json!({"attributes": {"gen_ai.input.messages": "IN-SECRET"}, "events": []}))
    );
    assert_eq!(ev[1].1["result_missing"], true);
    // A model call keeps hashing them as its request, unchanged.
    let ev = events(&map(vec![span(5, None, chat_attrs())]));
    assert!(ev[0].1.get("body_missing").is_none());
    // `content: reject` sees them on a tool span.
    let m = map_request(
        &request(vec![strands_latest_tool(6, vec![])]),
        &AG,
        ContentPolicy::Reject,
        &mut Memory::new(1000),
    );
    assert_eq!(m.rejected_content, 1);
}

/// Spans captured from Bifrost 2.10.0 (OpenTelemetry plugin), reduced to the
/// attributes that matter.
#[test]
fn bifrost_rows() {
    let key = || {
        vec![
            kv("bifrost.virtual_key.id", s("vk-support")),
            kv("bifrost.virtual_key.name", s("support-bot")),
        ]
    };
    let http = |id, model: Option<&str>| {
        let mut a = vec![
            kv("http.route", s("/v1/chat/completions")),
            kv(
                "bifrost.request.id",
                s("f103803c-e767-4026-a0fd-6137f3c47e18"),
            ),
        ];
        if let Some(m) = model {
            a.push(kv("gen_ai.request.model", s(m)));
            a.push(kv("gen_ai.provider.name", s("openai")));
            a.push(kv("gen_ai.input.messages", s("PROMPT-SECRET")));
        }
        span(id, None, a)
    };
    let mut chat = chat_attrs();
    chat.extend(key());
    chat.push(kv("bifrost.provider.name", s("openai")));
    let tool = |id, parent, failed: bool, extra: Vec<KeyValue>| {
        let mut a = vec![
            kv("gen_ai.operation.name", s("execute_tool")),
            kv("gen_ai.tool.name", s("billing-charge_card")),
            kv(
                "gen_ai.tool.call.arguments",
                s("{\"amount\":\"ARG-SECRET\"}"),
            ),
            kv("gen_ai.tool.call.result", s("RESULT-SECRET")),
            kv("mcp.method.name", s("tools/call")),
            kv("bifrost.mcp.client.name", s("billing")),
        ];
        if failed {
            let v = Some(V::BoolValue(true));
            a.push(kv("bifrost.mcp.tool.is_error", AnyValue { value: v }));
        }
        a.extend(extra);
        span(id, Some(parent), a)
    };
    let m = map(vec![
        http(1, Some("gpt-4o")),
        span(2, Some(1), chat),
        // Refused by the virtual key: no provider was called.
        http(3, Some("gpt-4o")),
        http(4, None),
        tool(5, 4, false, key()),
        http(6, None),
        tool(7, 6, true, vec![]),
    ]);
    let ev = events(&m);
    let kinds: Vec<_> = ev.iter().map(|(k, _)| k.clone()).collect();
    assert_eq!(
        kinds,
        vec![
            Kind::LlmRequest,
            Kind::LlmResponse,
            Kind::McpCall,
            Kind::McpResult,
            Kind::McpCall,
            Kind::McpResult
        ]
    );
    assert_no_clear(&m, &["SECRET", "PERSONAL-ID"]);
    for (_, d) in &ev[..4] {
        assert_eq!(d["declared_agent_id"], "vk-support");
        assert_eq!(d["declared_agent_name"], "support-bot");
    }
    assert_eq!(ev[5].1["declared_agent_id"], "billing-agent");
    assert!(ev.iter().all(|(_, d)| d["convention"] == "gen_ai"));
    for (_, d) in &ev[2..] {
        assert_eq!(d["server"], "billing");
        assert_eq!(d["mcp_method"], "tools/call");
    }
    assert!(!ev[3].1.contains_key("status") && !ev[3].1.contains_key("error"));
    assert_eq!(ev[5].1["status"], "error");
    assert_eq!(ev[5].1["error"], "tool_failed");
}

/// Maps spans of another instrumentation scope.
fn map_scoped(scope: &str, spans: Vec<Span>) -> Mapped {
    let mut req = request(spans);
    if let Some(s) = req.resource_spans[0].scope_spans[0].scope.as_mut() {
        s.name = scope.into();
    }
    map_request(&req, &AG, ContentPolicy::Hash, &mut Memory::new(1000))
}

/// Spans captured from agentgateway 1.8.1 and 1.4.1, reduced to the
/// attributes that matter.
#[test]
fn agentgateway_rows() {
    let call = |id, extra: Vec<KeyValue>| {
        let mut a = vec![
            kv("mcp.method.name", s("tools/call")),
            kv("mcp.target", s("billing")),
            kv("server.address", s("127.0.0.1")),
            kv("gen_ai.tool.name", s("charge_card")),
            kv("gen_ai.tool.call.arguments", s("{\"n\":\"ARG-SECRET\"}")),
        ];
        a.extend(extra);
        span(id, None, a)
    };
    let outbound = |id, parent| {
        span(
            id,
            Some(parent),
            vec![
                kv("agentgateway.outbound.kind", s("Primary")),
                kv("mcp.method.name", s("tools/call")),
                kv("gen_ai.tool.name", s("charge_card")),
            ],
        )
    };
    let result = |r: &str| kv("gen_ai.tool.call.result", s(r));
    let model = |id, key: &str, status: &str| {
        let mut a = chat_attrs();
        a.push(kv(key, s(status)));
        span(id, None, a)
    };
    let spans = vec![
        outbound(2, 1),
        call(
            1,
            vec![result("{\"content\":[\"SECRET\"],\"isError\":false}")],
        ),
        outbound(4, 3),
        call(3, vec![result("{\"content\":[],\"isError\":true}")]),
        call(5, vec![kv("mcp.error.code", s("-32602"))]),
        // A text that only mentions the field, and a cut result.
        call(6, vec![result("{\"content\":[\"\\\"isError\\\":true\"]}")]),
        call(7, vec![result("{\"isError\":true,")]),
        model(8, "http.status", "500"),
        model(9, "http.response.status_code", "503"),
        model(10, "http.response.status_code", "200"),
    ];
    let m = map_scoped("agentgateway", spans.clone());
    assert_no_clear(&m, &["SECRET"]);
    let ev = events(&m);
    let of = |k: Kind| -> Vec<_> {
        let mut v = ev.iter().filter(|(x, _)| *x == k).map(|(_, d)| d.clone());
        v.by_ref().collect()
    };
    let calls = of(Kind::McpCall);
    assert_eq!(calls.len(), 5);
    for d in &calls {
        assert_eq!(d["server"], "billing");
        assert!(!d.contains_key("args_missing"));
    }
    let errors: Vec<_> = of(Kind::McpResult)
        .iter()
        .map(|d| d.get("error").cloned())
        .collect();
    let failed = Some(json!("tool_failed"));
    assert_eq!(errors, vec![None, failed.clone(), failed, None, None]);
    let errors: Vec<_> = of(Kind::LlmResponse)
        .iter()
        .map(|d| d.get("error").cloned())
        .collect();
    assert_eq!(errors, vec![Some(json!("500")), Some(json!("503")), None]);

    // The same attributes from another library are read as before.
    let m = map_scoped("other", spans);
    let ev = events(&m);
    assert!(ev.iter().all(|(_, d)| !d.contains_key("error")));
    let call = ev.iter().find(|(k, _)| *k == Kind::McpCall);
    assert_eq!(call.unwrap().1["server"], "mcp");
}

/// The MCP Python SDK's own span of a tool call: recorded alone, but never
/// instead of the span of the framework that ran the tool.
#[test]
fn bare_mcp_call_yields_to_a_tool_span() {
    let bare = |id, parent: Option<u8>, name: &str, kind| {
        let mut sp = span(
            id,
            parent,
            vec![
                kv("mcp.method.name", s("tools/call")),
                kv("gen_ai.agent.name", s("invoice_agent")),
            ],
        );
        sp.name = name.into();
        sp.kind = kind;
        sp
    };
    const NAME: &str = "MCP send tools/call lookup_invoice";
    let scope = "mcp-python-sdk";
    let m = map_scoped(scope, vec![bare(1, None, NAME, 3)]);
    let ev = events(&m);
    assert_eq!(ev.len(), 2);
    assert_eq!(ev[0].1["tool"], "lookup_invoice");
    assert_eq!(ev[0].1["server"], "mcp");
    assert_eq!(ev[0].1["args_missing"], true);
    // Without a name in the span, and the server's side of the call.
    let m = map_scoped(scope, vec![bare(1, None, "tools/call ", 3)]);
    assert_eq!(events(&m)[0].1["tool"], "unknown");
    assert!(events(&map_scoped(scope, vec![bare(1, None, NAME, 2)])).is_empty());
    assert!(events(&map_scoped("other", vec![bare(1, None, NAME, 3)])).is_empty());

    // Under a tool call, directly or through another span: the tool call is
    // the one recorded, with its hashes.
    let step = span(2, Some(3), vec![kv("gen_ai.agent.name", s("x"))]);
    let tool = span(3, None, tool_attrs());
    for spans in [
        vec![bare(1, Some(3), NAME, 3), tool.clone()],
        vec![bare(1, Some(2), NAME, 3), step, tool.clone()],
    ] {
        let m = map_scoped(scope, spans);
        assert_eq!(m.nested, 1);
        let ev = events(&m);
        assert_eq!(ev.len(), 2);
        assert!(!ev[0].1.contains_key("args_missing"));
        assert_eq!(ev[0].1["span_id"], crate::blob::hex(&sid(3)));
    }
}

/// OpenLLMetry: `traceloop.entity.*` is read on tool spans, only without the
/// GenAI attributes; the LangChain instrumentation's agent id is a run id.
#[test]
fn openllmetry_tool_spans() {
    let entity = |kind: &str| {
        vec![
            kv("traceloop.span.kind", s(kind)),
            kv("traceloop.entity.name", s("lookup_invoice")),
            kv("traceloop.entity.input", s("ARG-SECRET")),
            kv("traceloop.entity.output", s("RESULT-SECRET")),
        ]
    };
    let m = map(vec![
        span(1, None, entity("tool")),
        span(2, None, entity("workflow")),
    ]);
    assert_eq!((m.spans.len(), m.ignored), (1, 1));
    assert_no_clear(&m, &["SECRET"]);
    let ev = events(&m);
    assert_eq!(ev[0].1["tool"], "lookup_invoice");
    let hash = |k: &str, v: &str| hash_of(json!({"attributes": {k: v}, "events": []}));
    assert_eq!(
        ev[0].1["args_sha256"],
        hash("traceloop.entity.input", "ARG-SECRET")
    );
    assert_eq!(
        ev[1].1["result_sha256"],
        hash("traceloop.entity.output", "RESULT-SECRET")
    );

    // GenAI attributes keep the priority: their hashes do not change.
    let plain = events(&map(vec![span(1, None, tool_attrs())]));
    let mut both = tool_attrs();
    both.extend(entity("tool"));
    let both = events(&map(vec![span(1, None, both)]));
    assert_eq!(plain[0].1["args_sha256"], both[0].1["args_sha256"]);
    assert_eq!(plain[1].1["result_sha256"], both[1].1["result_sha256"]);
    assert_eq!(plain[0].1["tool"], both[0].1["tool"]);

    let run = || {
        let mut a = entity("tool");
        a.push(kv("gen_ai.agent.id", s("01a2a1f9-8bb0")));
        a.push(kv("gen_ai.agent.name", s("invoice_agent")));
        a.push(kv(
            "traceloop.association.properties.lc_tool_call_id",
            s("call_1"),
        ));
        vec![span(1, None, a)]
    };
    let ev = events(&map_scoped(
        "opentelemetry.instrumentation.langchain",
        run(),
    ));
    assert_eq!(ev[0].1["declared_agent_id"], "invoice_agent");
    assert_eq!(ev[0].1["call_id"], "call_1");
    assert_eq!(
        events(&map(run()))[0].1["declared_agent_id"],
        "01a2a1f9-8bb0"
    );
}

fn gemini_span(id: u8, parent: Option<u8>, op: &str, extra: Vec<KeyValue>) -> Span {
    let mut attrs = vec![
        kv("gen_ai.operation.name", s(op)),
        kv("gen_ai.agent.name", s("gemini-cli")),
        kv("gen_ai.agent.description", s("Gemini CLI is ...")),
        kv("gen_ai.conversation.id", s("session-1")),
    ];
    attrs.extend(extra);
    span(id, parent, attrs)
}

fn gemini_request(spans: Vec<Span>) -> ExportTraceServiceRequest {
    let mut r = request(spans);
    let rs = &mut r.resource_spans[0];
    rs.resource = Some(Resource {
        attributes: vec![
            kv("service.name", s("gemini-cli")),
            kv("service.version", s("v22.19.0")),
            kv("process.command_args", s("PROMPT-IN-ARGS")),
        ],
    });
    rs.scope_spans[0].scope = Some(InstrumentationScope {
        name: "gemini-cli".into(),
        version: "v1".into(),
    });
    rs.scope_spans[0].schema_url = String::new();
    r
}

#[test]
fn gemini_cli_rows() {
    let tool = |id, name: &str, extra: Vec<KeyValue>| {
        let mut a = vec![
            kv("gen_ai.tool.name", s(name)),
            kv("gen_ai.tool.call_id", s(&format!("call-{id}"))),
            kv("gen_ai.tool.description", s("TOOL-DESCRIPTION")),
        ];
        a.extend(extra);
        gemini_span(id, Some(1), "tool_call", a)
    };
    let mut failed = tool(4, "run_shell_command", vec![]);
    failed.status = Some(Status {
        code: super::proto::STATUS_CODE_ERROR,
        message: "ERROR-SECRET".into(),
    });
    let spans = vec![
        gemini_span(1, None, "schedule_tool_calls", vec![]),
        tool(2, "run_shell_command", vec![]),
        tool(
            3,
            "write_file",
            vec![
                kv("gen_ai.input.messages", s("{\"args\":\"ARG-SECRET\"}")),
                kv(
                    "gen_ai.output.messages",
                    s("{\"result\":\"RESULT-SECRET\"}"),
                ),
            ],
        ),
        failed,
        tool(5, "mcp_records_lookup", vec![]),
        // Without telemetry.traces: no tool name, no model.
        gemini_span(6, None, "tool_call", vec![]),
        gemini_span(7, None, "llm_call", vec![]),
        gemini_span(
            8,
            None,
            "llm_call",
            vec![
                kv("gen_ai.request.model", s("gemini-2.5-pro")),
                kv("gen_ai.prompt.name", s("prompt-id-1")),
                kv("gen_ai.system_instructions", s("SYSTEM-SECRET")),
                kv("gen_ai.tool.definitions", s("[]")),
                kv("gen_ai.usage.input_tokens", AnyValue::int(120)),
                kv("gen_ai.usage.output_tokens", AnyValue::int(7)),
            ],
        ),
        gemini_span(9, None, "user_prompt", vec![]),
    ];
    let m = map_request(
        &gemini_request(spans),
        &AG,
        ContentPolicy::Hash,
        &mut Memory::new(1000),
    );
    let ev = events(&m);
    let calls: Vec<_> = ev.iter().filter(|(k, _)| *k == Kind::McpCall).collect();
    let results: Vec<_> = ev.iter().filter(|(k, _)| *k == Kind::McpResult).collect();
    assert_eq!(
        calls
            .iter()
            .map(|(_, d)| d["tool"].clone())
            .collect::<Vec<_>>(),
        vec![
            json!("run_shell_command"),
            json!("write_file"),
            json!("run_shell_command")
        ]
    );
    for (_, d) in calls.iter().chain(&results) {
        assert_eq!(d["server"], "gemini-cli:local");
        assert_eq!(d["convention"], "gemini_cli");
        assert_eq!(d["declared_agent_name"], "gemini-cli");
        assert_eq!(d["conversation_id"], "session-1");
        assert_eq!(d["via"]["name"], "gemini-cli");
    }
    assert_eq!(calls[0].1["call_id"], "call-2");
    assert_eq!(calls[0].1["args_missing"], true);
    assert_eq!(
        calls[1].1["args_sha256"],
        hash_of(
            json!({"attributes": {"gen_ai.input.messages": "{\"args\":\"ARG-SECRET\"}"}, "events": []})
        )
    );
    assert_eq!(
        results[1].1["result_sha256"],
        hash_of(
            json!({"attributes": {"gen_ai.output.messages": "{\"result\":\"RESULT-SECRET\"}"}, "events": []})
        )
    );
    assert!(results[0].1.get("error").is_none());
    assert_eq!(results[2].1["error"], "error");
    let llm: Vec<_> = ev
        .iter()
        .filter(|(k, _)| matches!(k, Kind::LlmRequest | Kind::LlmResponse))
        .collect();
    assert_eq!(llm.len(), 2);
    for (_, d) in &llm {
        assert_eq!(d["model"], "gemini-2.5-pro");
        assert_eq!(d["provider"], "gemini");
        assert_eq!(d["operation"], "generate_content");
        assert_eq!(d["tokens_in"], 120);
    }
    assert_eq!(llm[1].1["tokens_out"], 7);
    assert_eq!(
        llm[0].1["body_sha256"],
        hash_of(
            json!({"attributes": {"gen_ai.system_instructions": "SYSTEM-SECRET",
            "gen_ai.tool.definitions": "[]"}, "events": []})
        )
    );
    assert_eq!(llm[1].1["body_missing"], true);
    // schedule_tool_calls, the MCP tool, the two spans without names and
    // user_prompt.
    assert_eq!(m.ignored, 5);
    assert_no_clear(
        &m,
        &[
            "SECRET",
            "TOOL-DESCRIPTION",
            "PROMPT-IN-ARGS",
            "prompt-id-1",
        ],
    );
}

#[test]
fn gemini_cli_table_needs_its_agent_name() {
    // Another agent's `tool_call` spans stay context under GEN_AI.
    let sp = span(
        2,
        None,
        vec![
            kv("gen_ai.operation.name", s("tool_call")),
            kv("gen_ai.agent.name", s("other-cli")),
            kv("gen_ai.tool.name", s("run_shell_command")),
        ],
    );
    assert!(events(&map(vec![sp])).is_empty());
    let a = vec![kv("gen_ai.agent.name", s("gemini-cli"))];
    assert_eq!(
        tables::table_for(None, &super::value::Attrs::new(&a)).map(|t| t.convention),
        Some("gemini_cli")
    );
}

#[test]
fn mcp_client_span_names_the_server() {
    let mut a = tool_attrs();
    a.push(kv("mcp.method.name", s("tools/call")));
    a.push(kv("server.address", s("mcp.internal")));
    a.push(kv("server.port", AnyValue::int(8443)));
    let ev = events(&map(vec![span(2, None, a.clone())]));
    assert_eq!(ev[0].1["server"], "mcp.internal:8443");
    assert_eq!(ev[0].1["mcp_method"], "tools/call");
    a.retain(|k| k.key != "server.port");
    assert_eq!(
        events(&map(vec![span(2, None, a.clone())]))[0].1["server"],
        "mcp.internal"
    );
    a.retain(|k| k.key != "server.address");
    assert_eq!(events(&map(vec![span(2, None, a)]))[0].1["server"], "mcp");
}

#[test]
fn innermost_call_wins_in_one_request() {
    let mut child = tool_attrs();
    child.push(kv("mcp.method.name", s("tools/call")));
    let m = map(vec![span(5, Some(4), child), span(4, None, tool_attrs())]);
    assert_eq!(m.nested, 1);
    assert_eq!(m.spans.len(), 1);
    assert_eq!(events(&m)[0].1["span_id"], "0000000000000005");
    assert_eq!(events(&m)[0].1["parent_span_id"], "0000000000000004");
}

#[test]
fn innermost_call_wins_across_requests() {
    let mut mem = Memory::new(1000);
    let first = map_request(
        &request(vec![span(9, Some(8), chat_attrs())]),
        &AG,
        ContentPolicy::Hash,
        &mut mem,
    );
    assert_eq!(first.spans.len(), 1);
    // Another agent's spans are not affected.
    let other = map_request(
        &request(vec![span(8, None, chat_attrs())]),
        &[2; 8],
        ContentPolicy::Hash,
        &mut mem,
    );
    assert_eq!(other.spans.len(), 1);
    let second = map_request(
        &request(vec![span(8, None, chat_attrs())]),
        &AG,
        ContentPolicy::Hash,
        &mut mem,
    );
    assert_eq!(second.nested, 1);
    assert!(second.spans.is_empty());
}

#[test]
fn retried_spans_are_recorded_once() {
    let mut mem = Memory::new(1000);
    let r = request(vec![span(1, None, chat_attrs())]);
    let first = map_request(&r, &AG, ContentPolicy::Hash, &mut mem);
    for s in &first.spans {
        mem.mark_recorded(s.key);
    }
    let again = map_request(&r, &AG, ContentPolicy::Hash, &mut mem);
    assert_eq!(again.duplicates, 1);
    assert!(again.spans.is_empty());
}

#[test]
fn invoke_agent_names_its_descendants() {
    let agent = span(
        1,
        None,
        vec![
            kv("gen_ai.operation.name", s("invoke_agent")),
            kv("gen_ai.agent.id", s("asst_123")),
            kv("gen_ai.agent.name", s("Billing helper")),
        ],
    );
    let step = span(
        2,
        Some(1),
        vec![kv("gen_ai.operation.name", s("agent_step"))],
    );
    let m = map(vec![span(3, Some(2), chat_attrs()), step, agent]);
    let ev = events(&m);
    assert_eq!(ev[0].1["declared_agent_id"], "asst_123");
    assert_eq!(ev[0].1["declared_agent_name"], "Billing helper");
    // Name only.
    let agent = span(
        1,
        None,
        vec![
            kv("gen_ai.operation.name", s("invoke_agent")),
            kv("gen_ai.agent.name", s("planner")),
        ],
    );
    let ev = events(&map(vec![agent, span(3, Some(1), tool_attrs())]));
    assert_eq!(ev[0].1["declared_agent_id"], "planner");
    // The span's own agent comes first.
    let mut own = chat_attrs();
    own.push(kv("gen_ai.agent.name", s("inner")));
    let agent = span(
        1,
        None,
        vec![
            kv("gen_ai.operation.name", s("invoke_agent")),
            kv("gen_ai.agent.name", s("outer")),
        ],
    );
    let ev = events(&map(vec![agent, span(3, Some(1), own)]));
    assert_eq!(ev[0].1["declared_agent_id"], "inner");
    // Parent missing from the request: service name.
    let ev = events(&map(vec![span(3, Some(77), chat_attrs())]));
    assert_eq!(ev[0].1["declared_agent_id"], "billing-agent");
    assert!(ev[0].1.get("declared_agent_name").is_none());
}

#[test]
fn errors_are_named_never_described() {
    let mut a = chat_attrs();
    a.push(kv("error.type", s("RateLimitError")));
    let mut sp = span(1, None, a);
    sp.status = Some(Status {
        message: "MESSAGE-WITH-PROMPT".into(),
        code: 2,
    });
    let m = map(vec![sp.clone()]);
    let ev = events(&m);
    assert!(ev[0].1.get("error").is_none());
    assert_eq!(ev[1].1["error"], "RateLimitError");
    assert_eq!(
        ev[1].1["error_message_sha256"],
        sha256_b64(b"MESSAGE-WITH-PROMPT")
    );
    assert_no_clear(&m, &["MESSAGE-WITH-PROMPT"]);

    sp.attributes.retain(|k| k.key != "error.type");
    sp.events.push(SpanEvent {
        time_unix_nano: 1,
        name: "exception".into(),
        attributes: vec![
            kv("exception.type", s("openai.APITimeoutError")),
            kv("exception.message", s("EXC-SECRET")),
        ],
    });
    let m = map(vec![sp.clone()]);
    assert_eq!(events(&m)[1].1["error"], "openai.APITimeoutError");
    assert_no_clear(&m, &["EXC-SECRET"]);

    sp.events.clear();
    sp.status = Some(Status {
        message: String::new(),
        code: 2,
    });
    let ev = events(&map(vec![sp.clone()]));
    assert_eq!(ev[1].1["error"], "error");
    assert!(ev[1].1.get("error_message_sha256").is_none());

    // OK and UNSET are not errors.
    sp.status = Some(Status {
        message: "x".into(),
        code: 1,
    });
    assert!(events(&map(vec![sp]))[1].1.get("error").is_none());

    let mut t = span(2, None, tool_attrs());
    t.attributes.retain(|k| k.key != "gen_ai.tool.call.result");
    t.status = Some(Status {
        message: String::new(),
        code: 2,
    });
    let ev = events(&map(vec![t]));
    assert_eq!(ev[1].1["error"], "error");
    assert_eq!(ev[1].1["result_missing"], true);
}

#[test]
fn openinference_rows() {
    let llm = span(
        1,
        Some(3),
        vec![
            kv("openinference.span.kind", s("LLM")),
            kv("llm.provider", s("openai")),
            kv("llm.system", s("openai")),
            kv("llm.model_name", s("gpt-4o-mini")),
            kv("llm.token_count.prompt", AnyValue::int(10)),
            kv("llm.token_count.completion", AnyValue::int(4)),
            kv("llm.input_messages.0.message.role", s("user")),
            kv("llm.input_messages.0.message.content", s("OI-PROMPT")),
            kv("input.value", s("OI-INPUT")),
            kv("llm.output_messages.0.message.content", s("OI-ANSWER")),
            kv("output.value", s("OI-OUTPUT")),
            kv("session.id", s("sess-9")),
            kv("user.id", s("OI-USER")),
            kv("metadata", s("OI-METADATA")),
        ],
    );
    let tool = span(
        2,
        Some(3),
        vec![
            kv("openinference.span.kind", s("TOOL")),
            kv("tool.name", s("search")),
            kv("tool.parameters", s("{\"q\": \"string\"}")),
            kv("input.value", s("OI-ARGS")),
            kv("output.value", s("OI-RESULT")),
        ],
    );
    let agent = span(
        3,
        None,
        vec![
            kv("openinference.span.kind", s("AGENT")),
            kv("agent.name", s("researcher")),
            kv("input.value", s("OI-TASK")),
        ],
    );
    let emb = span(
        4,
        None,
        vec![
            kv("openinference.span.kind", s("EMBEDDING")),
            kv("embedding.model_name", s("text-embedding-3-small")),
            kv("embedding.embeddings.0.embedding.text", s("OI-EMBED-TEXT")),
            kv("embedding.embeddings.0.embedding.vector", s("[0.1]")),
        ],
    );
    let chain = span(5, None, vec![kv("openinference.span.kind", s("CHAIN"))]);
    let m = map(vec![llm, tool, agent, emb, chain]);
    assert_eq!(m.ignored, 2);
    let ev = events(&m);
    assert_eq!(ev.len(), 6);
    let (_, req) = &ev[0];
    assert_eq!(req["convention"], "openinference");
    assert_eq!(req["provider"], "openai");
    assert_eq!(req["model"], "gpt-4o-mini");
    assert_eq!(req["conversation_id"], "sess-9");
    assert_eq!(req["declared_agent_id"], "researcher");
    assert_eq!(ev[1].1["tokens_out"], 4);
    assert_eq!(
        req["body_sha256"],
        hash_of(json!({"attributes": {
            "llm.input_messages.0.message.role": "user",
            "llm.input_messages.0.message.content": "OI-PROMPT",
            "input.value": "OI-INPUT"}, "events": []}))
    );
    assert_eq!(ev[2].0, Kind::McpCall);
    assert_eq!(ev[2].1["tool"], "search");
    assert_eq!(
        ev[2].1["args_sha256"],
        hash_of(json!({"attributes": {"input.value": "OI-ARGS"}, "events": []}))
    );
    assert_eq!(
        ev[3].1["result_sha256"],
        hash_of(json!({"attributes": {"output.value": "OI-RESULT"}, "events": []}))
    );
    assert_eq!(ev[4].1["operation"], "embeddings");
    assert_eq!(ev[4].1["model"], "text-embedding-3-small");
    assert_eq!(
        ev[4].1["body_sha256"],
        hash_of(
            json!({"attributes": {"embedding.embeddings.0.embedding.text": "OI-EMBED-TEXT"}, "events": []})
        )
    );
    assert_eq!(
        ev[5].1["body_sha256"],
        hash_of(
            json!({"attributes": {"embedding.embeddings.0.embedding.vector": "[0.1]"}, "events": []})
        )
    );
    assert_no_clear(&m, &["OI-"]);
}

#[test]
fn openinference_graph_node_names_agent_spans_only() {
    // CrewAI (OpenInference): the AGENT span has `graph.node.id` (the
    // agent's role) and no `agent.name`.
    let crew = span(
        9,
        None,
        vec![
            kv("openinference.span.kind", s("CHAIN")),
            kv("graph.node.id", s("not-an-agent")),
        ],
    );
    let agent = span(
        3,
        Some(9),
        vec![
            kv("openinference.span.kind", s("AGENT")),
            kv("graph.node.id", s("invoice_agent")),
        ],
    );
    let llm = span(
        1,
        Some(3),
        vec![
            kv("openinference.span.kind", s("LLM")),
            kv("llm.model_name", s("m")),
        ],
    );
    // A tool span's own graph node is not an agent: its agent comes from
    // the AGENT ancestor.
    let tool = span(
        2,
        Some(3),
        vec![
            kv("openinference.span.kind", s("TOOL")),
            kv("tool.name", s("t")),
            kv("graph.node.id", s("tool-node")),
        ],
    );
    let ev = events(&map(vec![llm, tool, agent, crew]));
    assert_eq!(ev.len(), 4);
    for (_, d) in &ev {
        assert_eq!(d["declared_agent_id"], "invoice_agent");
        assert_eq!(d["declared_agent_name"], "invoice_agent");
    }
    // `agent.name` wins over `graph.node.id`; a CHAIN's graph node is not
    // used, so the service name is the fallback.
    let named = span(
        3,
        None,
        vec![
            kv("openinference.span.kind", s("AGENT")),
            kv("agent.name", s("named")),
            kv("graph.node.id", s("node")),
        ],
    );
    let llm = span(1, Some(3), vec![kv("openinference.span.kind", s("LLM"))]);
    let ev = events(&map(vec![llm, named]));
    assert_eq!(ev[0].1["declared_agent_id"], "named");
    let chain = span(
        3,
        None,
        vec![
            kv("openinference.span.kind", s("CHAIN")),
            kv("graph.node.id", s("node")),
        ],
    );
    let llm = span(1, Some(3), vec![kv("openinference.span.kind", s("LLM"))]);
    let ev = events(&map(vec![llm, chain]));
    assert_eq!(ev[0].1["declared_agent_id"], "billing-agent");
}

#[test]
fn vercel_ai_rows() {
    let outer = span(
        1,
        None,
        vec![
            kv("ai.operationId", s("ai.generateText")),
            kv("ai.telemetry.functionId", s("support-bot")),
            kv("ai.prompt", s("VC-OUTER-PROMPT")),
            kv("ai.response.text", s("VC-OUTER-TEXT")),
        ],
    );
    let inner = span(
        2,
        Some(1),
        vec![
            kv("ai.operationId", s("ai.generateText.doGenerate")),
            kv("ai.model.provider", s("openai.chat")),
            kv("ai.model.id", s("gpt-4o")),
            kv("ai.response.model", s("gpt-4o-2024-08-06")),
            kv("ai.response.id", s("resp_1")),
            kv("ai.response.finishReason", s("tool-calls")),
            kv("ai.usage.promptTokens", AnyValue::int(20)),
            kv("ai.usage.completionTokens", AnyValue::int(8)),
            kv("ai.prompt.messages", s("VC-MESSAGES")),
            kv("ai.prompt.tools", s("VC-TOOLS")),
            kv("ai.response.text", s("VC-TEXT")),
            kv("ai.response.toolCalls", s("VC-CALLS")),
            kv("gen_ai.system", s("openai.chat")),
            kv("gen_ai.usage.input_tokens", AnyValue::int(20)),
        ],
    );
    let tool = span(
        3,
        Some(1),
        vec![
            kv("ai.operationId", s("ai.toolCall")),
            kv("ai.toolCall.name", s("lookup")),
            kv("ai.toolCall.id", s("call_9")),
            kv("ai.toolCall.args", s("VC-ARGS")),
            kv("ai.toolCall.result", s("VC-RESULT")),
        ],
    );
    let embed = span(
        4,
        None,
        vec![
            kv("ai.operationId", s("ai.embedMany.doEmbed")),
            kv("ai.model.provider", s("openai.embedding")),
            kv("ai.model.id", s("text-embedding-3-small")),
            kv("ai.usage.tokens", AnyValue::int(6)),
            kv("ai.values", s("VC-VALUES")),
            kv("ai.embeddings", s("VC-VECTORS")),
        ],
    );
    let m = map(vec![inner, tool, outer, embed]);
    assert_eq!(m.ignored, 1);
    let ev = events(&m);
    assert_eq!(ev.len(), 6);
    let (_, resp) = &ev[1];
    assert_eq!(resp["convention"], "vercel_ai");
    assert_eq!(resp["provider"], "openai.chat");
    assert_eq!(resp["model"], "gpt-4o-2024-08-06");
    assert_eq!(resp["request_model"], "gpt-4o");
    assert_eq!(resp["response_id"], "resp_1");
    assert_eq!(resp["finish_reasons"], json!(["tool-calls"]));
    assert_eq!(resp["tokens_in"], 20);
    assert_eq!(resp["tokens_out"], 8);
    assert_eq!(resp["declared_agent_id"], "support-bot");
    assert_eq!(
        ev[0].1["body_sha256"],
        hash_of(
            json!({"attributes": {"ai.prompt.messages": "VC-MESSAGES", "ai.prompt.tools": "VC-TOOLS"}, "events": []})
        )
    );
    assert_eq!(
        resp["body_sha256"],
        hash_of(
            json!({"attributes": {"ai.response.text": "VC-TEXT", "ai.response.toolCalls": "VC-CALLS"}, "events": []})
        )
    );
    assert_eq!(ev[2].1["tool"], "lookup");
    assert_eq!(ev[2].1["call_id"], "call_9");
    assert_eq!(ev[2].1["declared_agent_id"], "support-bot");
    assert_eq!(ev[4].1["operation"], "embeddings");
    assert_eq!(ev[4].1["tokens_in"], 6);
    assert_no_clear(&m, &["VC-"]);
}

#[test]
fn invalid_ids_are_rejected() {
    let mut bad_trace = span(1, None, chat_attrs());
    bad_trace.trace_id = vec![0; 16];
    let mut short_span = span(2, None, chat_attrs());
    short_span.span_id = vec![1, 2];
    let mut bad_parent = span(3, None, chat_attrs());
    bad_parent.parent_span_id = vec![1];
    let m = map(vec![
        bad_trace,
        short_span,
        bad_parent,
        span(4, None, chat_attrs()),
    ]);
    assert_eq!(m.received, 4);
    assert_eq!(m.rejected_invalid, 3);
    assert_eq!(m.rejected(), 3);
    assert_eq!(m.spans.len(), 1);
}

#[test]
fn reject_policy_refuses_spans_with_content() {
    let mut mem = Memory::new(1000);
    let mut ev_span = span(3, None, vec![kv("gen_ai.operation.name", s("chat"))]);
    ev_span.events.push(SpanEvent {
        time_unix_nano: 1,
        name: "gen_ai.user.message".into(),
        attributes: vec![],
    });
    let r = request(vec![
        span(1, None, chat_attrs()),
        span(2, None, vec![kv("gen_ai.operation.name", s("chat"))]),
        ev_span,
    ]);
    let m = map_request(&r, &AG, ContentPolicy::Reject, &mut mem);
    assert_eq!(m.rejected_content, 2);
    assert_eq!(m.spans.len(), 1);
}

#[test]
fn unknown_resources_and_scopes() {
    let r = ExportTraceServiceRequest {
        resource_spans: vec![ResourceSpans {
            resource: None,
            scope_spans: vec![ScopeSpans {
                scope: None,
                spans: vec![span(1, None, chat_attrs())],
                schema_url: String::new(),
            }],
            schema_url: "https://opentelemetry.io/schemas/1.36.0".into(),
        }],
    };
    let m = map_request(&r, &AG, ContentPolicy::Hash, &mut Memory::new(1000));
    let ev = events(&m);
    assert_eq!(ev[0].1["via"], json!({"name": "unknown_service"}));
    assert_eq!(ev[0].1["semconv"], "1.36.0");
    assert!(ev[0].1.get("otel_scope").is_none());
    assert!(ev[0].1.get("server").is_none());
}

#[test]
fn semconv_versions() {
    use mapping::semconv_version as v;
    assert_eq!(
        v("https://opentelemetry.io/schemas/1.37.0").as_deref(),
        Some("1.37.0")
    );
    assert_eq!(
        v("https://opentelemetry.io/schemas/1.40.0/").as_deref(),
        Some("1.40.0")
    );
    assert_eq!(v("https://example.com/x/1.0"), None);
    assert_eq!(v("https://opentelemetry.io/schemas/latest"), None);
    assert_eq!(v(""), None);
}

#[test]
fn patterns_and_content_keys() {
    assert!(Pattern::PrefixSuffix("a.", ".b").matches("a.0.b"));
    assert!(!Pattern::PrefixSuffix("a.", ".b").matches("a.b"));
    assert!(Pattern::Prefix("x.").matches("x.y"));
    assert!(tables::is_content_key("gen_ai.input.messages"));
    assert!(tables::is_content_key(
        "llm.output_messages.3.message.content"
    ));
    assert!(tables::is_content_key("ai.toolCall.args"));
    assert!(tables::is_content_key("traceloop.entity.input"));
    assert!(tables::is_content_key("traceloop.entity.output"));
    assert!(tables::is_content_key("gen_ai.task.input"));
    assert!(!tables::is_content_key("traceloop.entity.name"));
    assert!(!tables::is_content_key("gen_ai.request.model"));
    assert!(tables::is_content_event("gen_ai.choice"));
    assert!(!tables::is_content_event("exception"));
    assert!(content_hash(&span(1, None, vec![]), &tables::GEN_AI.request).is_none());
}

#[test]
fn fifo_set_forgets_oldest() {
    let mut f = mapping::FifoSet::new(2);
    assert!(f.is_empty());
    for i in 0..3u8 {
        f.insert([i; 33]);
    }
    f.insert([2; 33]);
    assert_eq!(f.len(), 2);
    assert!(!f.contains(&[0; 33]));
    assert!(f.contains(&[1; 33]) && f.contains(&[2; 33]));
}

// --- Body decoding and responses -------------------------------------------

fn gzip(b: &[u8]) -> Vec<u8> {
    let mut e = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    e.write_all(b).unwrap();
    e.finish().unwrap()
}

#[test]
fn decodes_protobuf_json_and_gzip() {
    let r = request(vec![span(1, None, chat_attrs())]);
    let pb = r.encode_to_vec();
    assert_eq!(
        decode_body(&pb, Encoding::Protobuf, None, 1 << 20).unwrap(),
        r
    );
    assert_eq!(
        decode_body(&gzip(&pb), Encoding::Protobuf, Some("gzip"), 1 << 20).unwrap(),
        r
    );
    assert_eq!(
        decode_body(&pb, Encoding::Protobuf, Some("identity"), 1 << 20).unwrap(),
        r
    );
    let js = br#"{"resourceSpans":[]}"#;
    assert!(
        decode_body(&gzip(js), Encoding::Json, Some("GZIP"), 1 << 20)
            .unwrap()
            .resource_spans
            .is_empty()
    );
    assert_eq!(
        decode_body(&pb, Encoding::Protobuf, Some("br"), 1 << 20),
        Err(Refusal::Unsupported("unsupported content encoding"))
    );
    assert!(matches!(
        decode_body(b"\xff\xff", Encoding::Protobuf, None, 1 << 20),
        Err(Refusal::Bad(_))
    ));
    assert!(matches!(
        decode_body(b"nope", Encoding::Json, Some("gzip"), 1 << 20),
        Err(Refusal::Bad(_))
    ));
}

#[test]
fn gzip_bombs_are_refused() {
    let big = vec![b' '; 2 << 20];
    assert_eq!(
        decode_body(&gzip(&big), Encoding::Json, Some("gzip"), 1 << 20),
        Err(Refusal::TooLarge)
    );
}

#[test]
fn content_types() {
    let mut h = HeaderMap::new();
    assert_eq!(Encoding::from_headers(&h), None);
    for (ct, e) in [
        ("application/x-protobuf", Some(Encoding::Protobuf)),
        ("application/protobuf", Some(Encoding::Protobuf)),
        ("Application/JSON; charset=utf-8", Some(Encoding::Json)),
        ("text/plain", None),
    ] {
        h.insert(http::header::CONTENT_TYPE, HeaderValue::from_static(ct));
        assert_eq!(Encoding::from_headers(&h), e, "{ct}");
    }
}

async fn body_of(r: Response) -> (StatusCode, HeaderMap, Vec<u8>) {
    let status = r.status();
    let headers = r.headers().clone();
    let b = axum::body::to_bytes(r.into_body(), 1 << 20).await.unwrap();
    (status, headers, b.to_vec())
}

#[tokio::test]
async fn responses_follow_otlp() {
    let (st, h, b) = body_of(success_response(Encoding::Protobuf, 0, "")).await;
    assert_eq!(st, StatusCode::OK);
    assert_eq!(h[http::header::CONTENT_TYPE], "application/x-protobuf");
    assert_eq!(
        proto::ExportTraceServiceResponse::decode(b.as_slice()).unwrap(),
        proto::ExportTraceServiceResponse::default()
    );
    let (_, _, b) = body_of(success_response(Encoding::Protobuf, 2, "m")).await;
    let r = proto::ExportTraceServiceResponse::decode(b.as_slice()).unwrap();
    assert_eq!(r.partial_success.unwrap().rejected_spans, 2);
    let (_, _, b) = body_of(success_response(Encoding::Json, 0, "")).await;
    assert_eq!(b, b"{}");
    let (_, _, b) = body_of(success_response(Encoding::Json, 3, "m")).await;
    let v: Value = serde_json::from_slice(&b).unwrap();
    assert_eq!(v["partialSuccess"]["rejectedSpans"], "3");

    for (refusal, code) in [
        (Refusal::Bad("x".into()), 400),
        (Refusal::TooLarge, 413),
        (Refusal::Unsupported("x"), 415),
        (Refusal::RateLimited, 429),
        (Refusal::Unavailable, 503),
    ] {
        let retry = matches!(refusal, Refusal::RateLimited | Refusal::Unavailable);
        let (st, h, b) = body_of(refusal_response(Encoding::Protobuf, &refusal)).await;
        assert_eq!(st.as_u16(), code);
        assert_eq!(h.contains_key(http::header::RETRY_AFTER), retry);
        assert!(proto::RpcStatus::decode(b.as_slice()).unwrap().code > 0);
        let (_, _, b) = body_of(refusal_response(Encoding::Json, &refusal)).await;
        let v: Value = serde_json::from_slice(&b).unwrap();
        assert!(v["message"].is_string());
    }
}

#[test]
fn span_budget() {
    let b = Budget::new(60);
    let t = Instant::now();
    assert!(b.take("a", 50, t));
    assert!(!b.take("a", 20, t));
    assert!(b.take("b", 60, t));
    assert!(b.take("a", 20, t + std::time::Duration::from_secs(10)));
}

#[test]
fn config_bounds() {
    let c = OtlpConfig::default();
    assert!(c.validate().is_ok());
    for bad in [
        OtlpConfig {
            max_body_bytes: 10,
            ..OtlpConfig::default()
        },
        OtlpConfig {
            max_decompressed_bytes: 1024,
            ..OtlpConfig::default()
        },
        OtlpConfig {
            max_spans_per_request: 0,
            ..OtlpConfig::default()
        },
        OtlpConfig {
            spans_per_minute: 10,
            ..OtlpConfig::default()
        },
        OtlpConfig {
            remembered_spans: 1,
            ..OtlpConfig::default()
        },
    ] {
        assert!(bad.validate().is_err());
    }
    let y: OtlpConfig = serde_saphyr::from_str("content: reject\nenabled: false\n").unwrap();
    assert_eq!(y.content, ContentPolicy::Reject);
    assert!(!y.enabled);
    assert!(serde_saphyr::from_str::<OtlpConfig>("nope: 1\n").is_err());
}

// --- Property tests ----------------------------------------------------------

fn any_value() -> impl Strategy<Value = AnyValue> {
    let leaf = prop_oneof![
        ".{0,12}".prop_map(V::StringValue),
        any::<bool>().prop_map(V::BoolValue),
        any::<i64>().prop_map(V::IntValue),
        any::<f64>().prop_map(V::DoubleValue),
        proptest::collection::vec(any::<u8>(), 0..8).prop_map(V::BytesValue),
    ]
    .prop_map(|v| AnyValue { value: Some(v) });
    leaf.prop_recursive(4, 32, 4, |inner| {
        prop_oneof![
            proptest::collection::vec(inner.clone(), 0..4).prop_map(|values| AnyValue {
                value: Some(V::ArrayValue(ArrayValue { values }))
            }),
            proptest::collection::vec(("[a-z.]{1,8}", inner), 0..4).prop_map(|kvs| AnyValue {
                value: Some(V::KvlistValue(KeyValueList {
                    values: kvs.into_iter().map(|(k, v)| KeyValue::new(k, v)).collect(),
                })),
            }),
        ]
    })
}

const KEYS: &[&str] = &[
    "gen_ai.operation.name",
    "gen_ai.provider.name",
    "gen_ai.system",
    "gen_ai.request.model",
    "gen_ai.usage.input_tokens",
    "gen_ai.tool.name",
    "gen_ai.agent.name",
    "gen_ai.response.finish_reasons",
    "llm.request.type",
    "openinference.span.kind",
    "ai.operationId",
    "mcp.method.name",
    "server.port",
];

fn arbitrary_span() -> impl Strategy<Value = Span> {
    (
        proptest::collection::vec(any::<u8>(), 0..18),
        proptest::collection::vec(any::<u8>(), 0..10),
        proptest::collection::vec(any::<u8>(), 0..10),
        proptest::collection::vec((proptest::sample::select(KEYS), any_value()), 0..8),
        any::<u64>(),
        0i32..4,
    )
        .prop_map(|(t, sp, p, kvs, time, code)| Span {
            trace_id: t,
            span_id: sp,
            parent_span_id: p,
            start_time_unix_nano: time,
            end_time_unix_nano: time,
            attributes: kvs.into_iter().map(|(k, v)| KeyValue::new(k, v)).collect(),
            status: Some(Status {
                message: String::new(),
                code,
            }),
            ..Default::default()
        })
}

const CONTENT_KEYS: &[&str] = &[
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.system_instructions",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
    "gen_ai.prompt.0.content",
    "input.value",
    "output.value",
    "llm.input_messages.0.message.content",
    "ai.prompt.messages",
    "ai.toolCall.args",
    "some.unknown.attribute",
    "user.id",
    "http.url",
];

proptest! {
    #![proptest_config(ProptestConfig::with_cases(128))]

    #[test]
    fn malformed_protobuf_never_panics(b in proptest::collection::vec(any::<u8>(), 0..2048)) {
        let _ = decode_body(&b, Encoding::Protobuf, None, 1 << 20);
        let _ = decode_body(&b, Encoding::Protobuf, Some("gzip"), 1 << 20);
        let _ = decode_body(&b, Encoding::Json, None, 1 << 20);
    }

    #[test]
    fn mutated_requests_never_panic(flips in proptest::collection::vec((any::<usize>(), any::<u8>()), 1..16)) {
        let mut pb = request(vec![span(1, None, chat_attrs()), span(2, Some(1), tool_attrs())]).encode_to_vec();
        for (i, x) in flips {
            let n = pb.len();
            pb[i % n] ^= x;
        }
        if let Ok(r) = decode_body(&pb, Encoding::Protobuf, None, 1 << 20) {
            let m = map_request(&r, &AG, ContentPolicy::Hash, &mut Memory::new(1000));
            for e in m.spans.iter().flat_map(|s| &s.events) {
                prop_assert!(undenia_format::json::check_value(&Value::Object(e.data.clone())).is_ok());
            }
        }
    }

    #[test]
    fn arbitrary_spans_map_to_chainable_events(spans in proptest::collection::vec(arbitrary_span(), 0..12)) {
        let m = map_request(&request(spans), &AG, ContentPolicy::Hash, &mut Memory::new(1000));
        prop_assert_eq!(
            m.received,
            m.spans.len() + m.rejected() + m.ignored + m.nested + m.duplicates
        );
        for e in m.spans.iter().flat_map(|s| &s.events) {
            prop_assert!(undenia_format::json::check_value(&Value::Object(e.data.clone())).is_ok());
            prop_assert_eq!(&e.data["source"], "declared");
            prop_assert!(matches!(e.kind, Kind::LlmRequest | Kind::LlmResponse | Kind::McpCall | Kind::McpResult));
        }
    }

    /// Content and unknown attributes never appear in clear, whatever the
    /// convention and wherever they are (attributes, events, status).
    #[test]
    fn content_never_leaks(
        secret in "[A-Za-z0-9]{12,40}",
        base in proptest::sample::select(vec![0usize, 1, 2, 3, 4]),
        keys in proptest::collection::vec(proptest::sample::select(CONTENT_KEYS), 1..5),
        in_event in any::<bool>(),
    ) {
        let secret = format!("Z{secret}");
        let mut attrs = match base {
            0 => vec![kv("gen_ai.operation.name", s("chat"))],
            1 => vec![kv("gen_ai.operation.name", s("execute_tool")), kv("gen_ai.tool.name", s("t"))],
            2 => vec![kv("openinference.span.kind", s("LLM"))],
            3 => vec![kv("openinference.span.kind", s("TOOL"))],
            _ => vec![kv("ai.operationId", s("ai.toolCall"))],
        };
        let content: Vec<KeyValue> = keys
            .iter()
            .map(|k| kv(k, AnyValue { value: Some(V::KvlistValue(KeyValueList {
                values: vec![kv("text", s(&secret))] })) }))
            .collect();
        let mut sp = span(1, None, vec![]);
        if in_event {
            sp.events.push(SpanEvent { time_unix_nano: 1, name: "gen_ai.user.message".into(), attributes: content });
            sp.events.push(SpanEvent { time_unix_nano: 2, name: "exception".into(),
                attributes: vec![kv("exception.message", s(&secret))] });
        } else {
            attrs.extend(content);
        }
        sp.attributes = attrs;
        sp.status = Some(Status { message: secret.clone(), code: 2 });
        let m = map(vec![sp]);
        prop_assert_eq!(m.spans.len(), 1);
        let text = serde_json::to_string(&events(&m)).unwrap();
        prop_assert!(!text.contains(&secret));
    }
}

// --- Logs: GenAI content sent as log events ---------------------------------

use super::logs::{self as lg, LogBuffer, LogState, Part};
use super::proto::{ExportLogsServiceRequest, LogRecord, ResourceLogs, ScopeLogs};

fn log(span_id: u8, name: &str, attrs: Vec<KeyValue>, body: Option<AnyValue>) -> LogRecord {
    LogRecord {
        time_unix_nano: 10 + u64::from(span_id),
        observed_time_unix_nano: 0,
        body,
        attributes: attrs,
        trace_id: TRACE.to_vec(),
        span_id: sid(span_id),
        event_name: name.into(),
    }
}

fn logs_request(records: Vec<LogRecord>) -> ExportLogsServiceRequest {
    ExportLogsServiceRequest {
        resource_logs: vec![ResourceLogs {
            resource: None,
            scope_logs: vec![ScopeLogs {
                scope: None,
                log_records: records,
                schema_url: String::new(),
            }],
            schema_url: String::new(),
        }],
    }
}

fn body_of_kv(pairs: &[(&str, &str)]) -> AnyValue {
    AnyValue {
        value: Some(V::KvlistValue(KeyValueList {
            values: pairs.iter().map(|(k, v)| kv(k, s(v))).collect(),
        })),
    }
}

/// The documented digest of a content log record, computed independently.
fn record_digest(name: &str, attrs: Value, body: Value) -> String {
    hash_of(json!({"name": name, "attributes": attrs, "body": body}))
}

#[test]
fn log_record_digests_follow_the_documented_form() {
    let r = log(
        1,
        "gen_ai.user.message",
        vec![kv("gen_ai.system", s("openai"))],
        Some(body_of_kv(&[("content", "LOG-PROMPT")])),
    );
    assert_eq!(
        lg::digests(&r),
        vec![(
            Part::Input,
            record_digest(
                "gen_ai.user.message",
                json!({"gen_ai.system": "openai"}),
                json!({"content": "LOG-PROMPT"})
            )
        )]
    );
    // Older SDKs name the event with the `event.name` attribute, which is
    // not part of the digest.
    let mut old = r.clone();
    old.event_name.clear();
    old.attributes
        .push(kv("event.name", s("gen_ai.user.message")));
    assert_eq!(lg::digests(&old), lg::digests(&r));
    let choice = log(
        1,
        "gen_ai.choice",
        vec![],
        Some(body_of_kv(&[("message", "LOG-ANSWER")])),
    );
    assert_eq!(lg::digests(&choice)[0].0, Part::Output);
    // Inference details: split by attribute, no body.
    let details = log(
        1,
        "gen_ai.client.inference.operation.details",
        vec![
            kv("gen_ai.input.messages", s("LOG-IN")),
            kv("gen_ai.output.messages", s("LOG-OUT")),
            kv("gen_ai.request.model", s("m")),
        ],
        None,
    );
    let d = lg::digests(&details);
    assert_eq!(d.len(), 2);
    assert_eq!(
        d[0],
        (
            Part::Input,
            record_digest(
                "gen_ai.client.inference.operation.details",
                json!({"gen_ai.input.messages": "LOG-IN"}),
                Value::Null
            )
        )
    );
    assert_eq!(d[1].0, Part::Output);
    // Anything else is not GenAI content.
    assert!(lg::digests(&log(1, "app.started", vec![kv("x", s("y"))], None)).is_empty());
    assert!(lg::digests(&log(1, "", vec![], Some(s("plain log line")))).is_empty());
}

#[test]
fn log_digests_fold_into_the_span_events() {
    let mut sp = span(1, None, chat_attrs());
    sp.attributes.retain(|kv| !tables::is_content_key(&kv.key));
    let m = map(vec![sp]);
    let mut events = m.spans.into_iter().next().unwrap().events;
    assert_eq!(events[0].data["body_missing"], true);
    let d = |part, time, seq, sha: &str| lg::LogDigest {
        part,
        time,
        seq,
        sha256: sha.into(),
        truncated: false,
    };
    // Out of order on purpose: folded in time order.
    let logs = vec![
        d(Part::Input, 20, 2, "b-digest"),
        d(Part::Output, 30, 3, "c-digest"),
        d(Part::Input, 10, 1, "a-digest"),
    ];
    assert!(!lg::needs_logs(&events, &logs));
    assert!(lg::needs_logs(&events, &logs[..1][..0]));
    assert_eq!(lg::attach(&mut events, logs), 3);
    assert_eq!(
        events[0].data["body_sha256"],
        hash_of(json!({"span": null, "logs": ["a-digest", "b-digest"]}))
    );
    assert_eq!(events[0].data["body_log_records"], 2);
    assert!(events[0].data.get("body_missing").is_none());
    assert_eq!(
        events[1].data["body_sha256"],
        hash_of(json!({"span": null, "logs": ["c-digest"]}))
    );
    // A span that has content of its own keeps its hash inside the fold.
    let m = map(vec![span(2, None, chat_attrs())]);
    let mut events = m.spans.into_iter().next().unwrap().events;
    let own = events[0].data["body_sha256"].clone();
    lg::attach(&mut events, vec![d(Part::Input, 1, 1, "x")]);
    assert_eq!(
        events[0].data["body_sha256"],
        hash_of(json!({"span": own, "logs": ["x"]}))
    );
    // Tool calls: input records are the arguments, output the result.
    let m = map(vec![span(3, None, vec![kv("gen_ai.tool.name", s("t"))])]);
    let mut events = m.spans.into_iter().next().unwrap().events;
    assert_eq!(lg::attach(&mut events, vec![d(Part::Input, 1, 1, "y")]), 1);
    assert_eq!(events[0].data["args_log_records"], 1);
    assert_eq!(events[1].data["result_missing"], true);
    for e in &events {
        assert!(undenia_format::json::check_value(&Value::Object(e.data.clone())).is_ok());
    }
}

#[test]
fn log_buffer_is_bounded_in_size_and_time() {
    let now = std::time::Instant::now();
    let mut b = LogBuffer::new(100, std::time::Duration::from_secs(5));
    for i in 0..1000u32 {
        let mut k = [0u8; 33];
        k[..4].copy_from_slice(&i.to_be_bytes());
        b.push(k, Part::Input, 1, "d".into(), now);
        assert!(b.len() <= 100);
    }
    assert_eq!(b.len(), 100);
    assert_eq!(b.dropped, 900);
    // The newest are kept.
    let mut last = [0u8; 33];
    last[..4].copy_from_slice(&999u32.to_be_bytes());
    assert_eq!(b.take(&last, now).len(), 1);
    assert_eq!(b.len(), 99);
    // Everything goes after the time to live.
    let later = now + std::time::Duration::from_secs(6);
    b.expire(later);
    assert!(b.is_empty());
    // Activity of an agent expires too.
    b.mark_active(AG, now);
    assert!(b.is_active(&AG, now));
    assert!(!b.is_active(&AG, later));
    assert!(!b.is_active(&[9; 8], now));
}

#[test]
fn held_spans_are_bounded_and_released_in_order() {
    let mut st = LogState::new(
        100,
        std::time::Duration::from_secs(60),
        3,
        std::time::Duration::from_secs(1),
    );
    let now = std::time::Instant::now();
    let agent = crate::token::AgentIdentity {
        id: "a".into(),
        name: "A".into(),
        token_id: "t".into(),
    };
    let mut overflow = 0;
    for i in 1..=10u8 {
        let m = map(vec![span(i, None, vec![kv("gen_ai.tool.name", s("t"))])]);
        let sp = m.spans.into_iter().next().unwrap();
        if st
            .hold(lg::Held {
                due: now + std::time::Duration::from_millis(u64::from(i)),
                agent: agent.clone(),
                agent_key: AG,
                span: sp,
                logs: vec![],
            })
            .is_some()
        {
            overflow += 1;
        }
        assert!(st.held.len() <= 3);
    }
    assert_eq!(overflow, 7);
    assert!(st.due(now, false).is_empty());
    let due = st.due(now + std::time::Duration::from_millis(9), false);
    assert_eq!(due.len(), 2);
    assert_eq!(st.due(now, true).len(), 1);
}

#[test]
fn logs_requests_map_to_digests_only() {
    let req = logs_request(vec![
        log(
            1,
            "gen_ai.user.message",
            vec![],
            Some(body_of_kv(&[("content", "LOG-SECRET")])),
        ),
        log(1, "other", vec![], Some(s("LOG-SECRET"))),
        LogRecord {
            trace_id: vec![],
            ..log(2, "gen_ai.choice", vec![], Some(s("LOG-SECRET")))
        },
    ]);
    let now = std::time::Instant::now();
    let mut b = LogBuffer::new(100, std::time::Duration::from_secs(60));
    let m = lg::map_logs(&req, &AG, ContentPolicy::Hash, &mut b, now);
    assert_eq!(
        m,
        lg::LogsMapped {
            received: 3,
            buffered: 1,
            ignored: 2,
            rejected: 0
        }
    );
    assert_eq!(b.len(), 1);
    assert!(b.is_active(&AG, now));
    assert!(!format!("{b:?}").contains("LOG-SECRET"));
    // `content: reject` refuses every GenAI record, linked or not.
    let mut b = LogBuffer::new(100, std::time::Duration::from_secs(60));
    let m = lg::map_logs(&req, &AG, ContentPolicy::Reject, &mut b, now);
    assert_eq!(m.rejected, 2);
    assert!(b.is_empty());
    assert!(!b.is_active(&AG, now));
    assert_eq!(lg::record_count(&req), 3);
}

#[test]
fn logs_json_and_protobuf_decode_alike() {
    let req = logs_request(vec![log(
        1,
        "gen_ai.user.message",
        vec![kv("gen_ai.system", s("openai"))],
        Some(body_of_kv(&[("content", "hi")])),
    )]);
    let pb = req.encode_to_vec();
    let from_pb = decode_logs_body(&gzip(&pb), Encoding::Protobuf, Some("gzip"), 1 << 20).unwrap();
    assert_eq!(from_pb, req);
    let js = json!({"resourceLogs": [{"scopeLogs": [{"logRecords": [{
        "timeUnixNano": "11", "traceId": "07070707070707070707070707070707",
        "spanId": "0000000000000001", "eventName": "gen_ai.user.message",
        "attributes": [{"key": "gen_ai.system", "value": {"stringValue": "openai"}}],
        "body": {"kvlistValue": {"values": [{"key": "content", "value": {"stringValue": "hi"}}]}}
    }]}]}]});
    let from_js = decode_logs_body(
        &serde_json::to_vec(&js).unwrap(),
        Encoding::Json,
        None,
        1 << 20,
    )
    .unwrap();
    assert_eq!(from_js, req);
    assert!(matches!(
        decode_logs_body(b"\xff\xff", Encoding::Protobuf, None, 1 << 20),
        Err(Refusal::Bad(_))
    ));
    assert!(matches!(
        decode_logs_body(b"[]", Encoding::Json, None, 1 << 20),
        Err(Refusal::Bad(_))
    ));
}

#[test]
fn grpc_status_of_refusals() {
    use tonic::Code;
    for (r, c) in [
        (Refusal::Bad("x".into()), Code::InvalidArgument),
        (Refusal::TooLarge, Code::InvalidArgument),
        (Refusal::Unsupported("x"), Code::InvalidArgument),
        (Refusal::RateLimited, Code::Unavailable),
        (Refusal::Unavailable, Code::Unavailable),
    ] {
        assert_eq!(grpc::status_of(&r).code(), c);
    }
    assert!(!success_protobuf(Signal::Logs, 2, "m").is_empty());
    assert!(success_protobuf(Signal::Traces, 0, "").is_empty());
    assert!(success_protobuf(Signal::Metrics, 3, "m").is_empty());
}

#[test]
fn logs_config_bounds() {
    let ok = OtlpConfig::default();
    ok.validate().unwrap();
    for bad in [
        OtlpConfig {
            logs_buffer: 1,
            ..OtlpConfig::default()
        },
        OtlpConfig {
            logs_ttl_secs: 0,
            ..OtlpConfig::default()
        },
        OtlpConfig {
            logs_ttl_secs: 1,
            logs_wait_ms: 2_000,
            ..OtlpConfig::default()
        },
        OtlpConfig {
            max_held_spans: 0,
            ..OtlpConfig::default()
        },
    ] {
        assert!(bad.validate().is_err(), "{bad:?}");
    }
}

proptest! {
    /// No log body or attribute ever leaves the receiver in clear: what is
    /// buffered and what is folded into the events are hashes only.
    #[test]
    fn log_bodies_never_leak(
        secret in "[A-Za-z0-9]{12,40}",
        name in proptest::sample::select(vec![
            "gen_ai.user.message", "gen_ai.system.message", "gen_ai.assistant.message",
            "gen_ai.tool.message", "gen_ai.choice", "gen_ai.client.inference.operation.details",
            "something.else",
        ]),
        body in any_value(),
        in_attr in any::<bool>(),
    ) {
        let secret = format!("Z{secret}");
        let mut attrs = vec![kv("gen_ai.system", s("openai"))];
        if in_attr {
            attrs.push(kv("gen_ai.input.messages", s(&secret)));
            attrs.push(kv("gen_ai.output.messages", s(&secret)));
        }
        let wrapped = AnyValue { value: Some(V::ArrayValue(ArrayValue { values: vec![body, s(&secret)] })) };
        let req = logs_request(vec![log(1, name, attrs, Some(wrapped))]);
        let now = std::time::Instant::now();
        let mut b = LogBuffer::new(100, std::time::Duration::from_secs(60));
        lg::map_logs(&req, &AG, ContentPolicy::Hash, &mut b, now);
        let dbg = format!("{b:?}");
        prop_assert!(!dbg.contains(&secret));
        let m = map(vec![span(1, None, vec![
            kv("gen_ai.operation.name", s("chat")), kv("gen_ai.request.model", s("m"))])]);
        let mut sp = m.spans.into_iter().next().unwrap();
        let logs = b.take(&sp.log_key, now);
        lg::attach(&mut sp.events, logs);
        let text = serde_json::to_string(&sp.events.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
        prop_assert!(!text.contains(&secret));
        for e in &sp.events {
            prop_assert!(undenia_format::json::check_value(&Value::Object(e.data.clone())).is_ok());
        }
    }
}

// --- Pydantic AI fallback attempts (#139) --------------------------------------

/// A `model request attempt` span of Pydantic AI 2.x: request model and
/// provider, no operation name, failed.
fn attempt_span(id: u8, parent: u8) -> Span {
    let mut sp = span(
        id,
        Some(parent),
        vec![
            kv("gen_ai.provider.name", s("openai")),
            kv("gen_ai.system", s("openai")),
            kv("gen_ai.request.model", s("always-fails")),
            kv("pydantic_ai.model_request.attempt", AnyValue::int(0)),
        ],
    );
    sp.name = "model request attempt always-fails".into();
    sp.status = Some(Status {
        message: "ModelHTTPError: status_code: 400".into(),
        code: super::proto::STATUS_CODE_ERROR,
    });
    sp
}

fn backup_chat(id: u8) -> Span {
    let mut attrs = chat_attrs();
    attrs.push(kv("gen_ai.agent.name", s("invoice_agent")));
    span(id, None, attrs)
}

#[test]
fn fallback_attempt_and_answer_are_both_recorded() {
    // In one request, and across requests (the attempt ends, and is
    // exported, before the `chat` span that answered).
    let m = map(vec![attempt_span(2, 1), backup_chat(1)]);
    assert_eq!(m.nested, 0);
    let ev = events(&m);
    assert_eq!(ev.len(), 4);
    let attempt: Vec<_> = ev
        .iter()
        .filter(|(_, d)| d["span_id"] == "0000000000000002")
        .collect();
    assert_eq!(attempt.len(), 2);
    let (_, resp) = attempt[1];
    assert_eq!(resp["model"], "always-fails");
    assert_eq!(resp["operation"], "chat");
    assert_eq!(resp["error"], "error");
    assert_eq!(resp["body_missing"], true);
    // The attempt is named after its nearest named ancestor in the request.
    assert_eq!(resp["declared_agent_id"], "invoice_agent");
    let answer: Vec<_> = ev
        .iter()
        .filter(|(_, d)| d["span_id"] == "0000000000000001")
        .collect();
    assert_eq!(answer.len(), 2);
    assert_eq!(answer[1].1["model"], "gpt-4o-2024-08-06");
    assert!(answer[1].1.get("error").is_none());
    assert!(answer[0].1.get("body_missing").is_none());

    let mut mem = Memory::new(1000);
    let first = map_request(
        &request(vec![attempt_span(2, 1)]),
        &AG,
        ContentPolicy::Hash,
        &mut mem,
    );
    assert_eq!(first.spans.len(), 1);
    let second = map_request(
        &request(vec![backup_chat(1)]),
        &AG,
        ContentPolicy::Hash,
        &mut mem,
    );
    assert_eq!(second.nested, 0);
    assert_eq!(second.spans.len(), 1);
}

#[test]
fn attempts_are_still_wrapped_by_nothing_else() {
    // The marker only exempts the attempt itself: a plain model-call child
    // still makes its parent a wrapper.
    let mut child = chat_attrs();
    child.retain(|kv| kv.key != "gen_ai.operation.name");
    let m = map(vec![span(2, Some(1), child), backup_chat(1)]);
    assert_eq!(m.nested, 1);
    assert_eq!(m.spans.len(), 1);
}

#[test]
fn pydantic_ai_1_0_agent_name_on_its_scope_only() {
    let run = |scope: &str| {
        let mut req = request(vec![
            span(
                1,
                None,
                vec![
                    kv("agent_name", s("invoice_agent")),
                    kv("model_name", s("m")),
                ],
            ),
            span(2, Some(1), chat_attrs()),
        ]);
        req.resource_spans[0].scope_spans[0].scope = Some(InstrumentationScope {
            name: scope.into(),
            version: "1.0.0".into(),
        });
        map_request(&req, &AG, ContentPolicy::Hash, &mut Memory::new(100))
    };
    let named = run("pydantic-ai");
    assert_eq!(named.ignored, 1);
    for (_, d) in events(&named) {
        assert_eq!(d["declared_agent_id"], "invoice_agent");
        assert_eq!(d["declared_agent_name"], "invoice_agent");
    }
    // Elsewhere `agent_name` means nothing to the receiver.
    for (_, d) in events(&run("other-lib")) {
        assert_eq!(d["declared_agent_id"], "billing-agent");
    }
    assert_eq!(
        tables::scope_agent_name(None, &super::value::Attrs::default()),
        None
    );
}

// --- Codex CLI (#140) ------------------------------------------------------------

/// The `codex.tool_result` span event of Codex 0.170+ (OpenTelemetry name:
/// its source location).
fn codex_event(call_id: &str, namespace: &str, tool: &str, success: &str) -> SpanEvent {
    let origin = if namespace.starts_with("mcp__") {
        "mcp"
    } else {
        "builtin"
    };
    SpanEvent {
        time_unix_nano: 1_765_000_001_000_000_000,
        name: "event otel/src/tool_result.rs:54".into(),
        attributes: vec![
            kv("level", s("INFO")),
            kv("event.name", s("codex.tool_result")),
            kv("tool_name", s(tool)),
            kv("tool_namespace", s(namespace)),
            kv("call_id", s(call_id)),
            kv("duration_ms", s("32")),
            kv("success", s(success)),
            kv(
                "output_truncated",
                AnyValue {
                    value: Some(V::BoolValue(false)),
                },
            ),
            kv("arguments_length", s("170")),
            kv("output_length", s("146")),
            kv("tool_origin", s(origin)),
            kv("conversation.id", s("conv-9")),
        ],
    }
}

/// A dispatch span (`codex.tool.phase = dispatch`) and its child that
/// carries the event, as Codex exports them.
fn codex_spans(id: u8, event: SpanEvent) -> Vec<Span> {
    let mut dispatch = span(
        id,
        None,
        vec![
            kv("tool_name", s("exec_command")),
            kv("call_id", s("call_1")),
            kv("codex.tool.phase", s("dispatch")),
        ],
    );
    dispatch.name = "exec_command".into();
    let mut child = span(
        id + 1,
        Some(id),
        vec![kv("target", s("codex_core::tools::router"))],
    );
    child.name = "dispatch_tool_call_with_state".into();
    child.events.push(event);
    vec![child, dispatch]
}

fn codex_request(spans: Vec<Span>) -> ExportTraceServiceRequest {
    let mut req = request(spans);
    req.resource_spans[0].resource = Some(Resource {
        attributes: vec![
            kv("service.name", s("codex_exec")),
            kv("service.version", s("0.179.0")),
        ],
    });
    req.resource_spans[0].scope_spans[0].scope = Some(InstrumentationScope {
        name: "codex_exec".into(),
        version: String::new(),
    });
    req.resource_spans[0].scope_spans[0].schema_url = String::new();
    req
}

#[test]
fn codex_tool_events_give_call_and_result() {
    let mut spans = codex_spans(
        1,
        codex_event("call_1", "functions", "exec_command", "true"),
    );
    spans.extend(codex_spans(
        3,
        codex_event("call_2", "mcp__records", "lookup", "true"),
    ));
    spans.extend(codex_spans(
        5,
        codex_event("call_3", "mcp__records", "drop_table", "false"),
    ));
    spans.extend(codex_spans(
        7,
        codex_event("call_4", "mcp__", "odd", "maybe"),
    ));
    let m = map_request(
        &codex_request(spans),
        &AG,
        ContentPolicy::Hash,
        &mut Memory::new(100),
    );
    // The dispatch spans and nothing else are ignored.
    assert_eq!((m.spans.len(), m.ignored, m.nested), (4, 4, 0));
    let ev = events(&m);
    let pair = |call: &str| -> Vec<&(Kind, serde_json::Map<String, Value>)> {
        ev.iter().filter(|(_, d)| d["call_id"] == call).collect()
    };
    let shell = pair("call_1");
    assert_eq!(shell[0].0, Kind::McpCall);
    assert_eq!(shell[1].0, Kind::McpResult);
    let (call, result) = (&shell[0].1, &shell[1].1);
    assert_eq!(call["server"], "codex:local");
    assert_eq!(call["tool"], "exec_command");
    assert_eq!(call["tool_type"], "builtin");
    assert_eq!(call["convention"], "codex");
    assert_eq!(call["conversation_id"], "conv-9");
    assert_eq!(
        call["via"],
        json!({"name": "codex_exec", "version": "0.179.0"})
    );
    assert_eq!(call["declared_agent_id"], "codex_exec");
    assert_eq!(call["span_id"], "0000000000000002");
    assert_eq!(call["args_missing"], true);
    assert_eq!(result["result_missing"], true);
    assert_eq!(result["status"], "ok");
    assert!(result.get("error").is_none());
    // Nothing of the event but the mapped members.
    for k in ["duration_ms", "arguments_length", "level", "tool_namespace"] {
        assert!(call.get(k).is_none(), "{k}");
    }
    let mcp = pair("call_2");
    assert_eq!(mcp[0].1["server"], "records");
    assert_eq!(mcp[0].1["tool_type"], "mcp");
    let failed = &pair("call_3")[1].1;
    assert_eq!(failed["status"], "error");
    assert_eq!(failed["error"], "tool_failed");
    // An empty server name and an unknown outcome.
    let odd = &pair("call_4")[1].1;
    assert_eq!(odd["server"], "codex:local");
    assert!(odd.get("status").is_none());
    assert!(odd.get("error").is_none());
}

#[test]
fn codex_error_status_wins_over_success() {
    let mut spans = codex_spans(
        1,
        codex_event("call_1", "functions", "exec_command", "true"),
    );
    spans[0].status = Some(Status {
        message: "boom".into(),
        code: super::proto::STATUS_CODE_ERROR,
    });
    let m = map_request(
        &codex_request(spans),
        &AG,
        ContentPolicy::Hash,
        &mut Memory::new(100),
    );
    let result = &events(&m)[1].1;
    assert_eq!(result["status"], "error");
    assert_eq!(result["error"], "error");
    assert!(result["error_message_sha256"].is_string());
}

#[test]
fn codex_events_need_their_name_and_call_id() {
    let mut no_call = codex_event("x", "functions", "exec_command", "true");
    no_call.attributes.retain(|kv| kv.key != "call_id");
    let mut other = codex_event("x", "functions", "exec_command", "true");
    other.attributes[1] = kv("event.name", s("codex.tool_result_ready"));
    for ev in [no_call, other] {
        let m = map_request(
            &codex_request(codex_spans(1, ev)),
            &AG,
            ContentPolicy::Hash,
            &mut Memory::new(100),
        );
        assert!(m.spans.is_empty());
    }
    // The CODEX table is not tried on span attributes.
    let a = vec![kv("event.name", s("codex.tool_result"))];
    assert!(tables::table_for(None, &super::value::Attrs::new(&a)).is_none());
    assert!((tables::CODEX.detect)(&super::value::Attrs::new(&a)));
    assert_eq!(
        (tables::CODEX.classify)(&super::value::Attrs::new(&a)),
        Some(tables::Class::Tool)
    );
    assert_eq!(
        (tables::CODEX.classify)(&super::value::Attrs::default()),
        None
    );
}

/// Codex's `codex.tool_result` log record (content in clear).
fn codex_log(span_id: u8, call_id: &str, args: &str, output: &str, cut: &str) -> LogRecord {
    log(
        span_id,
        "event otel/src/tool_result.rs:54",
        vec![
            kv("event.name", s("codex.tool_result")),
            kv("call_id", s(call_id)),
            kv("arguments", s(args)),
            kv("output", s(output)),
            kv("output_truncated", s(cut)),
            kv("mcp_server", s("")),
            kv("agent_name", s("/home/someone")),
        ],
        None,
    )
}

#[test]
fn codex_log_records_give_argument_and_output_digests() {
    let r = codex_log(2, "call_1", "ARGS-SECRET", "OUTPUT-SECRET", "False");
    let d = lg::digests(&r);
    let doc = |k: &str, v: &str| record_digest("codex.tool_result", json!({k: v}), Value::Null);
    assert_eq!(
        d,
        vec![
            (Part::Input, doc("arguments", "ARGS-SECRET")),
            (Part::Output, doc("output", "OUTPUT-SECRET")),
        ]
    );
    assert!(lg::is_codex_tool_result(&r));
    assert!(!lg::codex_output_truncated(&r));
    assert!(lg::codex_output_truncated(&codex_log(
        2, "c", "a", "o", "true"
    )));
    // Other Codex records carry no content the receiver reads.
    let prompt = log(
        2,
        "event otel/src/events/session_telemetry.rs:1",
        vec![
            kv("event.name", s("codex.user_prompt")),
            kv("prompt", s("[REDACTED]")),
        ],
        None,
    );
    assert!(lg::digests(&prompt).is_empty());
    assert!(lg::is_codex_record(&prompt));
    assert!(!lg::is_codex_tool_result(&prompt));
    assert!(!lg::is_codex_record(&log(2, "x", vec![], None)));
}

#[test]
fn codex_logs_fold_into_the_tool_call_and_mark_the_agent() {
    let now = std::time::Instant::now();
    let mut b = LogBuffer::new(100, std::time::Duration::from_secs(60));
    // A Codex record without content marks the token as sending logs.
    let early = logs_request(vec![log(
        9,
        "event otel/x.rs:1",
        vec![kv("event.name", s("codex.conversation_starts"))],
        None,
    )]);
    let out = lg::map_logs(&early, &AG, ContentPolicy::Hash, &mut b, now);
    assert_eq!((out.buffered, out.ignored), (0, 1));
    assert!(b.is_active(&AG, now));
    // Not under `content: reject`.
    let mut other = LogBuffer::new(100, std::time::Duration::from_secs(60));
    lg::map_logs(&early, &AG, ContentPolicy::Reject, &mut other, now);
    assert!(!other.is_active(&AG, now));

    let cut = logs_request(vec![codex_log(
        2,
        "call_1",
        "ARGS-SECRET",
        "OUTPUT-SECRET",
        "True",
    )]);
    let out = lg::map_logs(&cut, &AG, ContentPolicy::Hash, &mut b, now);
    assert_eq!(out.buffered, 1);
    assert!(!format!("{b:?}").contains("SECRET"));
    let m = map_request(
        &codex_request(codex_spans(
            1,
            codex_event("call_1", "functions", "exec_command", "true"),
        )),
        &AG,
        ContentPolicy::Hash,
        &mut Memory::new(100),
    );
    let mut sp = m.spans.into_iter().next().unwrap();
    assert!(sp.content_in_logs);
    assert!(lg::needs_logs(&sp.events, &[]));
    let logs = b.take(&sp.log_key, now);
    assert_eq!(logs.len(), 2);
    assert!(!lg::needs_logs(&sp.events, &logs));
    assert_eq!(lg::attach(&mut sp.events, logs), 2);
    let args = hash_of(json!({"span": null, "logs": [record_digest(
        "codex.tool_result", json!({"arguments": "ARGS-SECRET"}), Value::Null)]}));
    let output = hash_of(json!({"span": null, "logs": [record_digest(
        "codex.tool_result", json!({"output": "OUTPUT-SECRET"}), Value::Null)]}));
    let (call, result) = (&sp.events[0].data, &sp.events[1].data);
    // The result repeats the arguments hash of its call.
    for d in [call, result] {
        assert_eq!(d["args_sha256"], args.as_str());
        assert_eq!(d["args_log_records"], 1);
        assert!(d.get("args_missing").is_none());
        assert!(d.get("args_truncated").is_none());
    }
    assert_eq!(result["result_sha256"], output.as_str());
    assert_eq!(result["result_truncated"], true);
    assert!(result.get("result_missing").is_none());
    let text =
        serde_json::to_string(&sp.events.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
    assert!(!text.contains("SECRET") && !text.contains("/home/"));
    // `content: reject` refuses the record.
    let mut r = LogBuffer::new(100, std::time::Duration::from_secs(60));
    let out = lg::map_logs(&cut, &AG, ContentPolicy::Reject, &mut r, now);
    assert_eq!((out.rejected, r.len()), (1, 0));
    // Other tables' spans do not wait without logs of their token.
    let m = map(vec![span(1, None, vec![kv("gen_ai.tool.name", s("t"))])]);
    assert!(!m.spans[0].content_in_logs);
}

proptest! {
    /// No argument or output of a Codex tool call ever leaves the receiver
    /// in clear, whatever it holds.
    #[test]
    fn codex_log_content_never_leaks(
        secret in "[A-Za-z0-9 /\"{}:]{12,60}",
        cut in any::<bool>(),
    ) {
        let secret = format!("Z{secret}");
        let now = std::time::Instant::now();
        let mut b = LogBuffer::new(100, std::time::Duration::from_secs(60));
        let req = logs_request(vec![codex_log(
            2, "call_1", &secret, &format!("{secret}-out"), if cut { "true" } else { "false" })]);
        lg::map_logs(&req, &AG, ContentPolicy::Hash, &mut b, now);
        let dbg = format!("{b:?}");
        prop_assert!(!dbg.contains(&secret));
        let m = map_request(
            &codex_request(codex_spans(1, codex_event("call_1", "functions", "exec_command", "true"))),
            &AG, ContentPolicy::Hash, &mut Memory::new(100));
        let mut sp = m.spans.into_iter().next().unwrap();
        let logs = b.take(&sp.log_key, now);
        lg::attach(&mut sp.events, logs);
        let text = serde_json::to_string(&sp.events.iter().map(|e| &e.data).collect::<Vec<_>>()).unwrap();
        prop_assert!(!text.contains(&secret));
        for e in &sp.events {
            prop_assert!(undenia_format::json::check_value(&Value::Object(e.data.clone())).is_ok());
        }
    }
}
