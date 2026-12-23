// SPDX-License-Identifier: Apache-2.0

//! LLM proxy end to end: fake OpenAI and Anthropic upstreams, recording,
//! streaming, and security properties.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::time::Duration;

use common::*;
use futures_util::StreamExt;
use serde_json::{json, Value};
use undenia_format::{Kind, Status};
use undenia_gateway::token::TokenAuthority;

fn client() -> reqwest::Client {
    reqwest::Client::builder().no_proxy().build().unwrap()
}

#[tokio::test]
async fn openai_chat_is_proxied_recorded_and_redacted() {
    let opts = GatewayOptions::default();
    let provider = start_provider(&opts.openai_key, &opts.anthropic_key).await;
    let gw = start_gateway(GatewayOptions {
        provider: Some(provider.addr),
        ..opts
    })
    .await;
    let token = gw.token("coder-1", 600);
    let leaked = format!("ghp_{}", "Zz9Y".repeat(9));
    let body = json!({
        "model": "gpt-4o",
        "messages": [{"role": "user", "content": format!("unique-prompt-marker use {leaked}")}]
    });
    let resp = client()
        .post(gw.url("/openai/v1/chat/completions"))
        .bearer_auth(&token)
        .json(&body)
        .send()
        .await
        .unwrap();
    assert_eq!(resp.status(), 200);
    // Provider key echoed by the upstream never reaches the agent.
    assert!(resp.headers().get("x-echo-key").is_none());
    assert!(resp.headers().get("openai-processing-ms").is_some());
    let request_id = resp
        .headers()
        .get("x-undenia-request-id")
        .unwrap()
        .to_str()
        .unwrap()
        .to_owned();
    let all_headers = format!("{:?}", resp.headers());
    assert!(!all_headers.contains(&gw.openai_key));
    let v: Value = resp.json().await.unwrap();
    assert_eq!(v["choices"][0]["message"]["content"], "Hello");

    // The upstream got the real key and never the gateway token.
    {
        let seen = provider.seen.lock().unwrap();
        let h = &seen.headers[0];
        assert_eq!(
            h.get("authorization").unwrap().to_str().unwrap(),
            format!("Bearer {}", gw.openai_key)
        );
        for (_, v) in h {
            assert!(!v.to_str().unwrap_or("").contains(&token));
        }
        // The prompt itself is forwarded unchanged.
        assert!(String::from_utf8_lossy(&seen.bodies[0]).contains(&leaked));
    }

    let rec = gw.rec.clone();
    let export_before = rec.export().unwrap();
    let (report, events, _dir) = gw.stop_verify_keep().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let k = kinds(&events);
    assert_eq!(k.first().unwrap(), "sensor.started");
    assert_eq!(k.last().unwrap(), "sensor.stopped");

    let req = events.iter().find(|e| e.kind == Kind::LlmRequest).unwrap();
    assert_eq!(req.agent.id, "coder-1");
    assert_eq!(req.data["provider"], "openai");
    assert_eq!(req.data["model"], "gpt-4o");
    assert_eq!(req.data["request_id"], request_id.as_str());
    assert_eq!(req.data["body_redactions"], 1);
    let res = events.iter().find(|e| e.kind == Kind::LlmResponse).unwrap();
    assert_eq!(res.data["tokens_in"], 9);
    assert_eq!(res.data["tokens_out"], 1);
    assert_eq!(res.data["model"], "gpt-4o-2024-08-06");
    assert_eq!(res.data["status"], 200);
    assert_eq!(res.data["outcome"], "complete");

    // Bodies are never inline: the prompt is absent from the journal.
    let export = String::from_utf8(rec.export().unwrap()).unwrap();
    assert!(!export.contains("unique-prompt-marker"));
    assert!(!String::from_utf8_lossy(&export_before).contains(&leaked));
    // The stored body is redacted and matches the chained hash.
    let stored = rec
        .read_body(req.data["body_sha256"].as_str().unwrap())
        .unwrap()
        .unwrap();
    let stored = String::from_utf8(stored).unwrap();
    assert!(stored.contains("unique-prompt-marker"));
    assert!(!stored.contains(&leaked));
    assert!(stored.contains("[REDACTED:github-token]"));
    let resp_body = rec
        .read_body(res.data["body_sha256"].as_str().unwrap())
        .unwrap()
        .unwrap();
    assert!(String::from_utf8(resp_body).unwrap().contains("Hello"));
}

#[tokio::test]
async fn openai_stream_and_responses_api() {
    let opts = GatewayOptions::default();
    let provider = start_provider(&opts.openai_key, &opts.anthropic_key).await;
    let gw = start_gateway(GatewayOptions {
        provider: Some(provider.addr),
        ..opts
    })
    .await;
    let token = gw.token("coder-2", 600);
    let resp = client()
        .post(gw.url("/openai/v1/chat/completions"))
        .bearer_auth(&token)
        .json(&json!({"model": "gpt-4o", "stream": true, "stream_options": {"include_usage": true}, "messages": []}))
        .send()
        .await
        .unwrap();
    assert_eq!(resp.status(), 200);
    assert!(resp.headers().get("set-cookie").is_none());
    assert!(resp.headers().get("x-echo-key").is_none());
    assert!(resp
        .headers()
        .get("content-type")
        .unwrap()
        .to_str()
        .unwrap()
        .starts_with("text/event-stream"));
    let text = resp.text().await.unwrap();
    assert!(text.contains("[DONE]"));

    let resp = client()
        .post(gw.url("/openai/v1/responses"))
        .header("authorization", format!("Bearer {token}"))
        .json(&json!({"model": "gpt-5", "input": "hi"}))
        .send()
        .await
        .unwrap();
    assert_eq!(resp.status(), 200);
    let _ = resp.text().await.unwrap();

    // Let the response events be written.
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let responses: Vec<_> = events
        .iter()
        .filter(|e| e.kind == Kind::LlmResponse)
        .collect();
    assert_eq!(responses.len(), 2);
    let stream = responses.iter().find(|e| e.data["stream"] == true).unwrap();
    assert_eq!(
        (
            stream.data["tokens_in"].clone(),
            stream.data["tokens_out"].clone()
        ),
        (json!(11), json!(2))
    );
    let r = responses
        .iter()
        .find(|e| e.data["endpoint"] == "/v1/responses")
        .unwrap();
    assert_eq!(
        (r.data["tokens_in"].clone(), r.data["tokens_out"].clone()),
        (json!(30), json!(4))
    );
}

#[tokio::test]
async fn anthropic_stream_is_forwarded_without_buffering() {
    let opts = GatewayOptions::default();
    let provider = start_provider(&opts.openai_key, &opts.anthropic_key).await;
    let gw = start_gateway(GatewayOptions {
        provider: Some(provider.addr),
        ..opts
    })
    .await;
    let token = gw.token("claude-code", 600);
    // Claude Code sends the token in x-api-key (ANTHROPIC_API_KEY).
    let resp = client()
        .post(gw.url("/anthropic/v1/messages"))
        .header("x-api-key", &token)
        .header("anthropic-version", "2023-06-01")
        .json(&json!({"model": "claude-sonnet-4-5", "max_tokens": 64, "stream": true, "messages": [{"role": "user", "content": "hi"}]}))
        .send()
        .await
        .unwrap();
    assert_eq!(resp.status(), 200);
    // The upstream echoed its key in x-api-key: it must be removed.
    assert!(resp.headers().get("x-api-key").is_none());
    assert_eq!(
        provider.seen.lock().unwrap().headers[0]
            .get("anthropic-version")
            .unwrap(),
        "2023-06-01"
    );
    let mut stream = resp.bytes_stream();
    let first = tokio::time::timeout(Duration::from_secs(5), stream.next())
        .await
        .expect("first event must arrive before the upstream finishes")
        .unwrap()
        .unwrap();
    assert!(String::from_utf8_lossy(&first).contains("message_start"));
    provider.release.notify_one();
    let mut rest = Vec::new();
    while let Some(c) = stream.next().await {
        rest.extend_from_slice(&c.unwrap());
    }
    assert!(String::from_utf8_lossy(&rest).contains("message_stop"));

    tokio::time::sleep(Duration::from_millis(300)).await;
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let res = events.iter().find(|e| e.kind == Kind::LlmResponse).unwrap();
    assert_eq!(res.data["provider"], "anthropic");
    assert_eq!(res.data["tokens_in"], 21);
    assert_eq!(res.data["tokens_out"], 6);
    assert_eq!(res.data["model"], "claude-sonnet-4-5");
    assert_eq!(res.data["upstream_response_id"], "msg_01");
}

#[tokio::test]
async fn requests_without_valid_token_are_refused() {
    let opts = GatewayOptions::default();
    let provider = start_provider(&opts.openai_key, &opts.anthropic_key).await;
    let gw = start_gateway(GatewayOptions {
        provider: Some(provider.addr),
        ..opts
    })
    .await;
    let url = gw.url("/openai/v1/chat/completions");
    let body = json!({"model": "gpt-4o", "messages": []});

    // No token.
    let r = client().post(&url).json(&body).send().await.unwrap();
    assert_eq!(r.status(), 401);
    // The real provider key is not a gateway token.
    let r = client()
        .post(&url)
        .bearer_auth(&gw.openai_key)
        .json(&body)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    // Expired token.
    let a = TokenAuthority::new(zeroize::Zeroizing::new(gw.token_key), None, 3600);
    let old = a
        .issue("coder", "", 60, undenia_gateway::util::now_secs() - 3600)
        .unwrap();
    let r = client()
        .post(&url)
        .bearer_auth(&old)
        .json(&body)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    let v: Value = r.json().await.unwrap();
    assert_eq!(v["error"]["message"], "expired gateway token");
    // Token signed with another key.
    let other = TokenAuthority::new(zeroize::Zeroizing::new([7u8; 32]), None, 3600);
    let forged = other
        .issue("coder", "", 60, undenia_gateway::util::now_secs())
        .unwrap();
    let r = client()
        .post(&url)
        .bearer_auth(&forged)
        .json(&body)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    // MCP and guard endpoints are protected too.
    let r = client()
        .post(gw.url("/_undenia/v1/mcp/call"))
        .json(&json!({"server": "fake", "tool": "echo"}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    // Health is public.
    let r = client().get(gw.url("/healthz")).send().await.unwrap();
    assert_eq!(r.status(), 200);

    assert!(
        provider.seen.lock().unwrap().headers.is_empty(),
        "upstream must not be called"
    );
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    assert!(!events.iter().any(|e| e.kind == Kind::LlmRequest));
}

#[tokio::test]
async fn limits_are_enforced() {
    let opts = GatewayOptions::default();
    let provider = start_provider(&opts.openai_key, &opts.anthropic_key).await;
    let gw = start_gateway(GatewayOptions {
        provider: Some(provider.addr),
        max_request_bytes: 4096,
        burst: 4,
        requests_per_minute: 1,
        response_timeout_secs: 1,
        ..opts
    })
    .await;
    let token = gw.token("coder", 600);
    let big =
        json!({"model": "gpt-4o", "messages": [{"role": "user", "content": "x".repeat(10_000)}]});
    let r = client()
        .post(gw.url("/openai/v1/chat/completions"))
        .bearer_auth(&token)
        .json(&big)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 413);

    // Unknown upstream and traversal.
    let r = client()
        .post(gw.url("/nope/v1/chat/completions"))
        .bearer_auth(&token)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 404);

    // Upstream too slow to answer: 504, and the failure is recorded.
    let r = client()
        .post(gw.url("/openai/v1/slow"))
        .bearer_auth(&token)
        .json(&json!({"model": "gpt-4o"}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 504);

    // Burst of 4 is now exhausted (3 used above + this one); next is 429.
    let r = client()
        .get(gw.url("/openai/v1/models"))
        .bearer_auth(&token)
        .send()
        .await
        .unwrap();
    assert_ne!(r.status(), 429);
    let r = client()
        .get(gw.url("/openai/v1/models"))
        .bearer_auth(&token)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 429);
    // Another agent has its own bucket.
    let r = client()
        .post(gw.url("/openai/v1/chat/completions"))
        .bearer_auth(gw.token("other", 600))
        .json(&json!({"model": "gpt-4o", "messages": []}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200);
    let _ = r.text().await;

    tokio::time::sleep(Duration::from_millis(300)).await;
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    assert!(events
        .iter()
        .any(|e| e.kind == Kind::LlmResponse && e.data["outcome"] == "upstream_timeout"));
}

#[tokio::test]
async fn unreachable_upstream_is_a_recorded_502() {
    let gw = start_gateway(GatewayOptions::default()).await;
    let token = gw.token("coder", 600);
    let r = client()
        .post(gw.url("/openai/v1/chat/completions"))
        .bearer_auth(&token)
        .json(&json!({"model": "gpt-4o", "messages": []}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 502);
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    assert!(events
        .iter()
        .any(|e| e.kind == Kind::LlmResponse && e.data["outcome"] == "upstream_error"));
}

#[tokio::test]
async fn sdk_declared_events_are_chained_and_attributed() {
    let gw = start_gateway(GatewayOptions::default()).await;
    let token = gw.token("sdk-agent", 600);
    let body = json!({"events": [{
        "v": 1, "type": "declared", "id": "0190a5b2-0000-7000-8000-000000000001",
        "time": "2026-12-08T16:21:00.000000000Z", "kind": "llm.request",
        "agent": {"id": "someone-else", "name": "x"},
        "data": {"provider": "openai", "model": "gpt-4o", "request_id": "r1",
                 "body_sha256": "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU", "tokens_in": 3, "tokens_out": 0},
        "sdk": {"name": "undenia-python", "version": "0.1.0"}
    }]});
    let c = client();
    let r = c
        .post(gw.url("/v1/declared"))
        .json(&body)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    let r = c
        .post(gw.url("/v1/declared"))
        .bearer_auth(&token)
        .json(&body)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 202);
    let bad = json!({"events": [{"v": 1, "type": "declared", "kind": "process.exec", "data": {}}]});
    let r = c
        .post(gw.url("/v1/declared"))
        .bearer_auth(&token)
        .json(&bad)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 400);
    assert_eq!(c.get(gw.url("/readyz")).send().await.unwrap().status(), 200);
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let e = events.iter().find(|e| e.kind == Kind::LlmRequest).unwrap();
    assert_eq!(e.agent.id, "sdk-agent");
    assert_eq!(e.data["source"], "declared");
    assert_eq!(e.data["declared_agent_id"], "someone-else");
}

/// A fake Gemini API: `generateContent` answers one JSON object,
/// `streamGenerateContent?alt=sse` two SSE events, without `alt=sse` one
/// JSON array (cumulative `usageMetadata`, as the Gemini API sends it).
async fn start_fake_gemini() -> std::net::SocketAddr {
    use axum::extract::{Path, RawQuery};
    use axum::response::IntoResponse;
    async fn models(Path(call): Path<String>, RawQuery(q): RawQuery) -> axum::response::Response {
        let chunk = |out: u64| {
            json!({"candidates": [{"content": {"parts": [{"text": "GEMINI-ANSWER-SECRET"}], "role": "model"}}],
                   "usageMetadata": {"promptTokenCount": 21, "candidatesTokenCount": out, "thoughtsTokenCount": 4},
                   "modelVersion": "gemini-2.5-flash-001", "responseId": "gresp-1"})
        };
        if call.ends_with(":streamGenerateContent") {
            if q.as_deref() == Some("alt=sse") {
                let body = format!("data: {}\r\n\r\ndata: {}\r\n\r\n", chunk(2), chunk(6));
                return ([("content-type", "text/event-stream")], body).into_response();
            }
            return axum::Json(json!([chunk(2), chunk(6)])).into_response();
        }
        axum::Json(chunk(3)).into_response()
    }
    let app = axum::Router::new().route("/v1beta/models/{call}", axum::routing::post(models));
    let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = l.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(l, app).await.unwrap() });
    addr
}

#[tokio::test]
async fn generic_upstream_reads_the_gemini_dialect() {
    let gemini = start_fake_gemini().await;
    let upstreams = format!(
        "  - name: gemini\n    kind: generic\n    provider: google\n    base_url: http://{gemini}\n  - name: other\n    kind: generic\n    base_url: http://{gemini}\n"
    );
    let gw = start_gateway(GatewayOptions {
        upstreams: &upstreams,
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("gemini-cli-1", 600);
    let body = json!({"contents": [{"role": "user", "parts": [{"text": "GEMINI-PROMPT-SECRET"}]}]});
    for path in [
        "/gemini/v1beta/models/gemini-2.5-flash:streamGenerateContent?alt=sse",
        "/gemini/v1beta/models/gemini-2.5-flash:streamGenerateContent",
        "/gemini/v1beta/models/gemini-2.5-pro:generateContent",
    ] {
        let resp = client()
            .post(gw.url(path))
            .header("x-goog-api-key", &token)
            .json(&body)
            .send()
            .await
            .unwrap();
        assert_eq!(resp.status(), 200, "{path}");
        assert!(resp.text().await.unwrap().contains("GEMINI-ANSWER-SECRET"));
    }
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    // Responses are recorded when their stream ends, in any order: pair them
    // with their request by request id.
    let requests: Vec<_> = events
        .iter()
        .filter(|e| e.kind == Kind::LlmRequest)
        .collect();
    assert_eq!(
        requests
            .iter()
            .map(|e| (e.data["model"].clone(), e.data["stream"].clone()))
            .collect::<Vec<_>>(),
        vec![
            (json!("gemini-2.5-flash"), json!(true)),
            (json!("gemini-2.5-flash"), json!(true)),
            (json!("gemini-2.5-pro"), json!(false)),
        ]
    );
    let responses: Vec<_> = events
        .iter()
        .filter(|e| e.kind == Kind::LlmResponse)
        .collect();
    assert_eq!(responses.len(), 3);
    let out: Vec<_> = requests
        .iter()
        .map(|q| {
            let e = responses
                .iter()
                .find(|r| r.data["request_id"] == q.data["request_id"])
                .unwrap();
            (
                e.data["tokens_in"].clone(),
                e.data["tokens_out"].clone(),
                e.data["model"].clone(),
                e.data["provider"].clone(),
            )
        })
        .collect();
    let m = json!("gemini-2.5-flash-001");
    let g = json!("google");
    assert_eq!(
        out,
        vec![
            (json!(21), json!(10), m.clone(), g.clone()),
            (json!(21), json!(10), m.clone(), g.clone()),
            (json!(21), json!(7), m, g),
        ]
    );
    assert!(responses
        .iter()
        .all(|e| e.data["upstream_response_id"] == "gresp-1"));
    let text = serde_json::to_string(&events).unwrap();
    assert!(!text.contains("SECRET"));
    assert!(!text.contains(&token));
}
