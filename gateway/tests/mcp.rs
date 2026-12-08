// SPDX-License-Identifier: Apache-2.0

//! MCP proxy end to end: a fake MCP server behind the gateway, an rmcp client
//! in front of it, tool policies, human approvals and the stdio wrapper path.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::sync::Arc;
use std::time::Duration;

use common::*;
use rmcp::model::{CallToolRequestParams, CallToolResult};
use rmcp::service::RunningService;
use rmcp::transport::streamable_http_client::StreamableHttpClientTransportConfig;
use rmcp::transport::StreamableHttpClientTransport;
use rmcp::{RoleClient, ServiceExt};
use serde_json::{json, Value};
use undenia_format::{Kind, Status};
use undenia_gateway::mcp::proxy::{Guard, McpProxy, Upstream, UpstreamSpec};
use undenia_gateway::mcp::remote::RemoteGuard;
use undenia_gateway::secret::Secret;

fn http() -> reqwest::Client {
    reqwest::Client::builder().no_proxy().build().unwrap()
}

async fn connect(gw: &TestGateway, token: &str) -> RunningService<RoleClient, ()> {
    let cfg = StreamableHttpClientTransportConfig::with_uri(gw.url("/mcp/fake")).auth_header(token);
    let t = StreamableHttpClientTransport::with_client(http(), cfg);
    ().serve(t).await.unwrap()
}

fn call(name: &'static str, args: Value) -> CallToolRequestParams {
    CallToolRequestParams::new(name).with_arguments(args.as_object().unwrap().clone())
}

fn text(r: &CallToolResult) -> String {
    serde_json::to_string(&r.content).unwrap()
}

async fn wait_pending(gw: &TestGateway) -> Value {
    for _ in 0..200 {
        let v: Value = http()
            .get(gw.admin_url("/v1/approvals"))
            .bearer_auth(&gw.admin_token)
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        if let Some(first) = v["approvals"].as_array().and_then(|a| a.first()) {
            return first.clone();
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    panic!("no pending approval");
}

#[tokio::test]
async fn policies_and_approvals_over_streamable_http() {
    let (mcp_addr, fake) = start_fake_mcp().await;
    let gw = start_gateway(GatewayOptions {
        mcp: Some(mcp_addr),
        ..Default::default()
    })
    .await;
    let token = gw.token("agent-mcp", 600);
    let client = connect(&gw, &token).await;

    let tools = client.peer().list_all_tools().await.unwrap();
    assert_eq!(tools.len(), 3);

    // allow
    let r = client
        .peer()
        .call_tool(call("echo", json!({"text": "hello"})))
        .await
        .unwrap();
    assert!(text(&r).contains("hello"));
    assert_ne!(r.is_error, Some(true));

    // deny by pattern: the upstream never sees the call
    let r = client
        .peer()
        .call_tool(call("drop_table", json!({"name": "users"})))
        .await
        .unwrap();
    assert_eq!(r.is_error, Some(true));
    assert!(text(&r).contains("blocked by policy"));

    // require_approval, approved through the admin API
    let peer = client.peer().clone();
    let pending_call = tokio::spawn(async move {
        peer.call_tool(call(
            "delete_db",
            json!({"db": "prod", "password": "hunter2hunter2"}),
        ))
        .await
        .unwrap()
    });
    let p = wait_pending(&gw).await;
    assert_eq!(p["action"], "mcp:fake/delete_db");
    assert_eq!(p["agent"], "agent-mcp");
    // Secrets in the arguments are redacted in the approver's view.
    assert!(!p["arguments"].to_string().contains("hunter2hunter2"));
    let id = p["request_id"].as_str().unwrap().to_owned();
    // The agent token cannot decide approvals.
    let r = http()
        .post(gw.admin_url(&format!("/v1/approvals/{id}")))
        .bearer_auth(&token)
        .json(&json!({"decision": "approve", "approver": "agent"}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    let r = http()
        .post(gw.admin_url(&format!("/v1/approvals/{id}")))
        .bearer_auth(&gw.admin_token)
        .json(&json!({"decision": "approve", "approver": "alice@example.com", "reason": "planned"}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 204);
    let r = pending_call.await.unwrap();
    assert_ne!(r.is_error, Some(true));

    // require_approval, denied
    let peer = client.peer().clone();
    let pending_call =
        tokio::spawn(async move { peer.call_tool(call("delete_db", json!({}))).await.unwrap() });
    let p = wait_pending(&gw).await;
    let id = p["request_id"].as_str().unwrap().to_owned();
    let r = http()
        .post(gw.admin_url(&format!("/v1/approvals/{id}")))
        .bearer_auth(&gw.admin_token)
        .json(&json!({"decision": "deny", "approver": "bob"}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 204);
    let r = pending_call.await.unwrap();
    assert_eq!(r.is_error, Some(true));
    assert!(text(&r).contains("approval denied"));

    assert_eq!(*fake.calls.lock().unwrap(), vec!["echo", "delete_db"]);

    drop(client);
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let calls: Vec<_> = events.iter().filter(|e| e.kind == Kind::McpCall).collect();
    assert_eq!(calls.len(), 4);
    assert!(calls.iter().all(|e| e.agent.id == "agent-mcp"));
    assert!(calls.iter().all(|e| e.data["server"] == "fake"));
    assert!(calls
        .iter()
        .all(|e| e.data["args_sha256"].as_str().unwrap().len() == 43));
    let results: Vec<_> = events
        .iter()
        .filter(|e| e.kind == Kind::McpResult)
        .collect();
    assert_eq!(results.len(), 4);
    assert_eq!(
        results
            .iter()
            .filter(|e| e.data["status"] == "blocked")
            .count(),
        2
    );
    let decided: Vec<_> = events
        .iter()
        .filter(|e| e.kind == Kind::ApprovalDecided)
        .collect();
    assert_eq!(decided.len(), 2);
    assert_eq!(decided[0].data["decision"], "approved");
    assert_eq!(decided[0].data["approver"], "alice@example.com");
    assert_eq!(decided[1].data["decision"], "denied");
    let requested = events
        .iter()
        .filter(|e| e.kind == Kind::ApprovalRequested)
        .count();
    assert_eq!(requested, 2);
    // call_id ties mcp.call to its approval and result.
    let cid = &decided[0].data["call_id"];
    assert!(results
        .iter()
        .any(|e| &e.data["call_id"] == cid && e.data["status"] == "ok"));
}

#[tokio::test]
async fn approval_timeout_fails_closed() {
    let (mcp_addr, fake) = start_fake_mcp().await;
    let gw = start_gateway(GatewayOptions {
        mcp: Some(mcp_addr),
        approval_timeout_secs: 1,
        ..Default::default()
    })
    .await;
    let client = connect(&gw, &gw.token("agent-t", 600)).await;
    let r = client
        .peer()
        .call_tool(call("delete_db", json!({})))
        .await
        .unwrap();
    assert_eq!(r.is_error, Some(true));
    assert!(text(&r).contains("timeout_denied"));
    assert!(fake.calls.lock().unwrap().is_empty());
    drop(client);
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let d = events
        .iter()
        .find(|e| e.kind == Kind::ApprovalDecided)
        .unwrap();
    assert_eq!(d.data["decision"], "timeout_denied");
    assert_eq!(d.data["approver"], "undenia-gateway");
}

#[tokio::test]
async fn mcp_endpoint_requires_token() {
    let (mcp_addr, _fake) = start_fake_mcp().await;
    let gw = start_gateway(GatewayOptions {
        mcp: Some(mcp_addr),
        ..Default::default()
    })
    .await;
    let r = http()
        .post(gw.url("/mcp/fake"))
        .header("accept", "application/json, text/event-stream")
        .json(&json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"x","version":"1"}}}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    // Admin API refuses missing or wrong tokens.
    let r = http()
        .get(gw.admin_url("/v1/approvals"))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    let r = http()
        .get(gw.admin_url("/v1/approvals"))
        .bearer_auth("x".repeat(gw.admin_token.len()))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 401);
    let r = http()
        .get(gw.admin_url("/v1/identity"))
        .bearer_auth(&gw.admin_token)
        .send()
        .await
        .unwrap();
    let v: Value = r.json().await.unwrap();
    assert_eq!(v["sensor"], gw.rec.sensor().to_string());
    let (report, _) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
}

/// The stdio wrapper path: a proxy whose guard is the daemon's HTTP API,
/// served to the client over an in-memory pipe as it would be over stdio.
#[tokio::test]
async fn wrapper_guard_records_through_the_daemon() {
    let (mcp_addr, fake) = start_fake_mcp().await;
    let gw = start_gateway(GatewayOptions::default()).await;
    let token = gw.token("stdio-agent", 600);
    let remote = RemoteGuard::new(
        &format!("http://{}", gw.addr),
        Secret::new(token),
        Duration::from_secs(10),
    )
    .unwrap();
    let upstream = Upstream::new(UpstreamSpec::Http {
        url: format!("http://{mcp_addr}/mcp"),
        bearer: None,
    });
    let proxy = McpProxy::new(
        "fake".into(),
        upstream,
        Guard::Remote(Arc::new(remote)),
        None,
    );
    let (server_io, client_io) = tokio::io::duplex(64 * 1024);
    tokio::spawn(async move {
        let running = proxy.serve(server_io).await.unwrap();
        let _ = running.waiting().await;
    });
    let client = ().serve(client_io).await.unwrap();
    let r = client
        .peer()
        .call_tool(call("echo", json!({"text": "via-wrapper"})))
        .await
        .unwrap();
    assert!(text(&r).contains("via-wrapper"));
    let r = client
        .peer()
        .call_tool(call("drop_table", json!({})))
        .await
        .unwrap();
    assert_eq!(r.is_error, Some(true));
    assert_eq!(*fake.calls.lock().unwrap(), vec!["echo"]);
    drop(client);

    // A wrapper whose daemon is unreachable refuses every call.
    let dead = RemoteGuard::new(
        "http://127.0.0.1:9",
        Secret::new("x"),
        Duration::from_secs(1),
    )
    .unwrap();
    let proxy = McpProxy::new(
        "fake".into(),
        Upstream::new(UpstreamSpec::Http {
            url: format!("http://{mcp_addr}/mcp"),
            bearer: None,
        }),
        Guard::Remote(Arc::new(dead)),
        None,
    );
    let (server_io, client_io) = tokio::io::duplex(64 * 1024);
    tokio::spawn(async move {
        if let Ok(running) = proxy.serve(server_io).await {
            let _ = running.waiting().await;
        }
    });
    let client = ().serve(client_io).await.unwrap();
    assert!(client
        .peer()
        .call_tool(call("echo", json!({"text": "x"})))
        .await
        .is_err());
    assert_eq!(*fake.calls.lock().unwrap(), vec!["echo"]);
    drop(client);

    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let calls: Vec<_> = events.iter().filter(|e| e.kind == Kind::McpCall).collect();
    assert_eq!(calls.len(), 2);
    assert!(calls.iter().all(|e| e.agent.id == "stdio-agent"));
    let ok = events
        .iter()
        .find(|e| e.kind == Kind::McpResult && e.data["status"] == "ok")
        .unwrap();
    assert_eq!(ok.data["result_stored"], true);
}

/// The real `undenia-gateway mcp-stdio` binary wrapping a stdio server.
#[tokio::test]
async fn stdio_wrapper_binary_end_to_end() {
    if std::process::Command::new("python3")
        .arg("--version")
        .output()
        .is_err()
    {
        eprintln!("python3 not available, skipping");
        return;
    }
    let gw = start_gateway(GatewayOptions::default()).await;
    let token = gw.token("stdio-bin", 600);
    let script = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/fake_mcp_stdio.py"
    );
    let mut cmd = tokio::process::Command::new(env!("CARGO_BIN_EXE_undenia-gateway"));
    cmd.args([
        "mcp-stdio",
        "--server",
        "fake",
        "--gateway",
        &format!("http://{}", gw.addr),
        "--",
        "python3",
        script,
    ])
    .env("UNDENIA_GATEWAY_TOKEN", &token)
    .env("NO_PROXY", "127.0.0.1")
    .env("no_proxy", "127.0.0.1");
    let transport = rmcp::transport::TokioChildProcess::new(cmd).unwrap();
    let client = ().serve(transport).await.unwrap();
    let tools = client.peer().list_all_tools().await.unwrap();
    assert_eq!(tools.len(), 2);
    let r = client
        .peer()
        .call_tool(call("echo", json!({"text": "from-stdio"})))
        .await
        .unwrap();
    assert!(text(&r).contains("from-stdio"));
    let r = client
        .peer()
        .call_tool(call("drop_table", json!({})))
        .await
        .unwrap();
    assert_eq!(r.is_error, Some(true));
    let _ = client.cancel().await;

    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let calls: Vec<_> = events.iter().filter(|e| e.kind == Kind::McpCall).collect();
    assert_eq!(calls.len(), 2);
    assert!(calls.iter().all(|e| e.agent.id == "stdio-bin"));
}
