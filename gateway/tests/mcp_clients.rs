// SPDX-License-Identifier: Apache-2.0

//! MCP client setups (#52): the token file used by long-running clients
//! (rotation without restart, fail closed when it is missing), the
//! `mcp-headers` helper, `token --out` and `mcp-config` as run from the
//! command line.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::process::Command;
use std::time::{Duration, Instant};

use common::*;
use rmcp::model::{CallToolRequestParams, CallToolResult};
use rmcp::ServiceExt;
use serde_json::{json, Value};
use undenia_format::{Kind, Status};
use undenia_gateway::token_file::write_token_file;

const BIN: &str = env!("CARGO_BIN_EXE_undenia-gateway");

fn call(name: &'static str, args: Value) -> CallToolRequestParams {
    CallToolRequestParams::new(name).with_arguments(args.as_object().unwrap().clone())
}

fn text(r: &CallToolResult) -> String {
    serde_json::to_string(&r.content).unwrap()
}

fn has_python() -> bool {
    Command::new("python3").arg("--version").output().is_ok()
}

/// A stdio server wrapped with `--token-file`: a rotated token is used from
/// the next call on, without restarting the client; a missing or expired
/// file refuses calls at once (fail closed) without hanging the client.
#[tokio::test]
async fn stdio_wrapper_reads_a_rotated_token_file() {
    if !has_python() {
        eprintln!("python3 not available, skipping");
        return;
    }
    let gw = start_gateway(GatewayOptions::default()).await;
    let dir = tempfile::tempdir().unwrap();
    let token_file = dir.path().join("token");
    write_token_file(&token_file, &gw.token("rotating-a", 600)).unwrap();
    let script = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/fake_mcp_stdio.py"
    );
    let mut cmd = tokio::process::Command::new(BIN);
    cmd.args([
        "mcp-stdio",
        "--server",
        "fake",
        "--gateway",
        &format!("http://{}", gw.addr),
        "--token-file",
        token_file.to_str().unwrap(),
        "--",
        "python3",
        script,
    ])
    .env_remove("UNDENIA_GATEWAY_TOKEN")
    .env("NO_PROXY", "127.0.0.1")
    .env("no_proxy", "127.0.0.1");
    let transport = rmcp::transport::TokioChildProcess::new(cmd).unwrap();
    let client = ().serve(transport).await.unwrap();

    let r = client
        .peer()
        .call_tool(call("echo", json!({"text": "first"})))
        .await
        .unwrap();
    assert!(text(&r).contains("first"));

    // The rotation job writes a token for another installation.
    write_token_file(&token_file, &gw.token("rotating-b", 600)).unwrap();
    let r = client
        .peer()
        .call_tool(call("echo", json!({"text": "second"})))
        .await
        .unwrap();
    assert!(text(&r).contains("second"));

    // No token file: the call is refused quickly, the session stays usable.
    std::fs::remove_file(&token_file).unwrap();
    let started = Instant::now();
    assert!(client
        .peer()
        .call_tool(call("echo", json!({"text": "third"})))
        .await
        .is_err());
    assert!(started.elapsed() < Duration::from_secs(5));

    // An expired token is refused by the gateway: fail closed as well.
    write_token_file(&token_file, &gw.token("rotating-c", 1)).unwrap();
    tokio::time::sleep(Duration::from_millis(2100)).await;
    assert!(client
        .peer()
        .call_tool(call("echo", json!({"text": "fourth"})))
        .await
        .is_err());

    // Back to a valid token: calls go through again.
    write_token_file(&token_file, &gw.token("rotating-d", 600)).unwrap();
    let r = client
        .peer()
        .call_tool(call("echo", json!({"text": "fifth"})))
        .await
        .unwrap();
    assert!(text(&r).contains("fifth"));
    let _ = client.cancel().await;

    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let agents: Vec<&str> = events
        .iter()
        .filter(|e| e.kind == Kind::McpCall)
        .map(|e| e.agent.id.as_str())
        .collect();
    assert_eq!(agents, vec!["rotating-a", "rotating-b", "rotating-d"]);
    let raw: String = events
        .iter()
        .map(|e| serde_json::to_string(&e.data).unwrap())
        .collect();
    for word in ["first", "second", "fifth"] {
        assert!(!raw.contains(word), "{word} leaked into the chain");
    }
}

#[test]
fn mcp_headers_prints_the_header_and_refuses_expired_tokens() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("token");
    let key = zeroize::Zeroizing::new([3u8; 32]);
    let auth = undenia_gateway::token::TokenAuthority::new(key, None, 3600);
    let now = undenia_gateway::util::now_secs();
    let t = auth.issue("helper", "", 600, now).unwrap();
    write_token_file(&file, &t).unwrap();
    let out = Command::new(BIN)
        .args(["mcp-headers", "--token-file", file.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(out.status.success());
    let v: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(v, json!({ "Authorization": format!("Bearer {t}") }));

    let old = auth.issue("helper", "", 10, now - 100).unwrap();
    write_token_file(&file, &old).unwrap();
    let out = Command::new(BIN)
        .args(["mcp-headers", "--token-file", file.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(!out.status.success());
    assert!(out.stdout.is_empty());
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("expired"), "{err}");
    assert!(!err.contains(&old), "the token must not be printed");

    let out = Command::new(BIN)
        .args(["mcp-headers", "--token-file", "/nonexistent/token"])
        .output()
        .unwrap();
    assert!(!out.status.success());
}

/// Writes a minimal gateway configuration whose secrets come from files.
fn write_config(dir: &std::path::Path, extra: &str) -> std::path::PathBuf {
    use base64::Engine;
    let key = |name: &str| {
        let p = dir.join(name);
        let mut b = [0u8; 32];
        getrandom::getrandom(&mut b).unwrap();
        std::fs::write(
            &p,
            base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(b),
        )
        .unwrap();
        p
    };
    let (signing, token, admin) = (key("signing"), key("token"), key("admin"));
    let cfg = dir.join("gateway.yaml");
    std::fs::write(
        &cfg,
        format!(
            "listen: 127.0.0.1:9787\n\
             data_dir: {data}\n\
             identity:\n  signing_key: {{ file: {s} }}\n\
             auth:\n  token_key: {{ file: {t} }}\n\
             admin:\n  token: {{ file: {a} }}\n\
             recording:\n  store_bodies: false\n\
             {extra}",
            data = dir.join("data").display(),
            s = signing.display(),
            t = token.display(),
            a = admin.display(),
        ),
    )
    .unwrap();
    cfg
}

#[test]
fn token_out_writes_a_private_file_and_formats() {
    let dir = tempfile::tempdir().unwrap();
    let cfg = write_config(dir.path(), "");
    let out_file = dir.path().join("client-token");
    let st = Command::new(BIN)
        .args([
            "token",
            "--config",
            cfg.to_str().unwrap(),
            "--agent",
            "laptop-1",
        ])
        .args(["--ttl", "600", "--out", out_file.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(
        st.status.success(),
        "{}",
        String::from_utf8_lossy(&st.stderr)
    );
    assert!(st.stdout.is_empty(), "--out prints nothing");
    let t = std::fs::read_to_string(&out_file).unwrap();
    assert!(t.starts_with("ugw1."));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&out_file).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o600);
    }
    let env = Command::new(BIN)
        .args([
            "token",
            "-c",
            cfg.to_str().unwrap(),
            "--agent",
            "a",
            "--format",
            "env",
        ])
        .output()
        .unwrap();
    let line = String::from_utf8(env.stdout).unwrap();
    assert!(line.starts_with("UNDENIA_GATEWAY_TOKEN=ugw1."), "{line}");
    let hj = Command::new(BIN)
        .args(["token", "-c", cfg.to_str().unwrap(), "--agent", "a"])
        .args(["--format", "header-json"])
        .output()
        .unwrap();
    let v: Value = serde_json::from_slice(&hj.stdout).unwrap();
    assert!(v["Authorization"]
        .as_str()
        .unwrap()
        .starts_with("Bearer ugw1."));
}

#[test]
fn mcp_config_command_line() {
    let dir = tempfile::tempdir().unwrap();
    let cfg = write_config(
        dir.path(),
        "mcp:\n  servers:\n    - name: github\n      url: https://mcp.example.com/mcp\n",
    );
    let run = |args: &[&str]| {
        Command::new(BIN)
            .arg("mcp-config")
            .args(args)
            .output()
            .unwrap()
    };

    // HTTP server declared in the configuration; address taken from `listen`.
    let out = run(&[
        "--client",
        "cursor",
        "--server",
        "github",
        "-c",
        cfg.to_str().unwrap(),
    ]);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let v: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(
        v["mcpServers"]["github"]["url"],
        "http://127.0.0.1:9787/mcp/github"
    );
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("# json: ~/.cursor/mcp.json"), "{err}");
    assert!(err.contains("Format reference: https://cursor.com/docs"));

    // Undeclared HTTP server: refused with the declared names.
    let out = run(&[
        "--client",
        "cursor",
        "--server",
        "jira",
        "-c",
        cfg.to_str().unwrap(),
    ]);
    assert!(!out.status.success());
    assert!(String::from_utf8_lossy(&out.stderr).contains("declared: github"));

    // A host the gateway does not accept for MCP is flagged.
    let out = run(&[
        "--client",
        "zed",
        "--server",
        "github",
        "-c",
        cfg.to_str().unwrap(),
        "--gateway",
        "https://gateway.example.com",
    ]);
    assert!(out.status.success());
    assert!(String::from_utf8_lossy(&out.stderr).contains("not in mcp.allowed_hosts"));

    // Stdio server: no configuration needed.
    let out = run(&[
        "--client", "codex", "--server", "fs", "--", "npx", "-y", "srv",
    ]);
    assert!(out.status.success());
    let s = String::from_utf8(out.stdout).unwrap();
    assert!(s.starts_with("[mcp_servers.fs]\n"), "{s}");

    // Unknown client.
    let out = run(&["--client", "notepad", "--server", "fs", "--", "x"]);
    assert!(!out.status.success());
    assert!(String::from_utf8_lossy(&out.stderr).contains("claude-code"));

    // Listening on every interface: the snippet uses loopback and says so.
    let dir2 = tempfile::tempdir().unwrap();
    let cfg2 = write_config(dir2.path(), "");
    let text = std::fs::read_to_string(&cfg2)
        .unwrap()
        .replace("127.0.0.1:9787", "0.0.0.0:9787");
    std::fs::write(&cfg2, text).unwrap();
    let out = run(&[
        "--client",
        "cline",
        "--server",
        "fs",
        "-c",
        cfg2.to_str().unwrap(),
        "--",
        "x",
    ]);
    assert!(out.status.success());
    assert!(String::from_utf8_lossy(&out.stderr).contains("pass --gateway"));
    assert!(String::from_utf8_lossy(&out.stdout).contains("http://127.0.0.1:9787"));
}
