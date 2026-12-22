// SPDX-License-Identifier: Apache-2.0

//! Snapshots of every snippet printed by `undenia-gateway mcp-config`, the
//! example files in `examples/mcp-clients/`, and checks that each snippet
//! parses in its format with the fields its client documents.
//!
//! After a deliberate change: `UPDATE_SNAPSHOTS=1 cargo test -p
//! undenia-gateway --test mcp_config_snapshots`, then review the diff.
//! The JSON schemas published by Codex, Gemini CLI and OpenCode are checked
//! by `examples/mcp-clients/ci/check_configs.py` (it needs the network).

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde_json::Value;
use undenia_gateway::mcp_config::{
    render, Client, Format, Options, ServerSpec, Snippet, Transport, TOKEN_PLACEHOLDER,
};

const STDIO_CMD: [&str; 4] = [
    "npx",
    "-y",
    "@modelcontextprotocol/server-filesystem",
    "/srv/work",
];

fn stdio(name: &str) -> ServerSpec {
    ServerSpec {
        name: name.into(),
        transport: Transport::Stdio(STDIO_CMD.iter().map(|s| (*s).to_owned()).collect()),
    }
}

fn http(name: &str) -> ServerSpec {
    ServerSpec {
        name: name.into(),
        transport: Transport::Http,
    }
}

fn token_file_opts() -> Options {
    Options {
        token_file: Some("/home/dev/.config/undenia/gateway-token".into()),
        ..Options::default()
    }
}

fn remote_opts() -> Options {
    Options {
        gateway: "https://gateway.example.com".into(),
        token_env: "UNDENIA_TOKEN_LAPTOP".into(),
        bin: "/usr/local/bin/undenia-gateway".into(),
        ..Options::default()
    }
}

fn manifest() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

/// The example files: a wrapped stdio server and a Streamable HTTP server.
fn examples() -> BTreeMap<PathBuf, Snippet> {
    let dir = manifest().join("examples/mcp-clients");
    let mut m = BTreeMap::new();
    for c in Client::ALL {
        if c == Client::ClaudeDesktop {
            let s = render(c, &Options::default(), &[stdio("filesystem")]).unwrap();
            m.insert(dir.join("claude-desktop.json"), s);
            let s = render(c, &remote_opts(), &[http("github")]).unwrap();
            m.insert(dir.join("claude-desktop-connector.txt"), s);
            continue;
        }
        let s = render(
            c,
            &Options::default(),
            &[stdio("filesystem"), http("github")],
        )
        .unwrap();
        let name = match c {
            Client::Continue => "continue.mcpServers.yaml".to_owned(),
            Client::Goose => "goose.config.yaml".to_owned(),
            Client::Codex => "codex.config.toml".to_owned(),
            other => format!("{}.{}", other.id(), other.format().extension()),
        };
        m.insert(dir.join(name), s);
    }
    m
}

/// Every variant, one file per client and variant.
fn snapshots() -> BTreeMap<PathBuf, Snippet> {
    let dir = manifest().join("tests/snapshots/mcp-config");
    let mut m = BTreeMap::new();
    for c in Client::ALL {
        let ext = |s: &Snippet| s.format.extension();
        let mut put = |variant: &str, s: Snippet| {
            m.insert(dir.join(format!("{}.{variant}.{}", c.id(), ext(&s))), s);
        };
        put(
            "stdio",
            render(c, &Options::default(), &[stdio("filesystem")]).unwrap(),
        );
        put(
            "http",
            render(c, &Options::default(), &[http("github")]).unwrap(),
        );
        put(
            "stdio-token-file",
            render(c, &token_file_opts(), &[stdio("filesystem")]).unwrap(),
        );
        if c.has_headers_helper() {
            put(
                "http-token-file",
                render(c, &token_file_opts(), &[http("github")]).unwrap(),
            );
        }
        put(
            "remote",
            render(c, &remote_opts(), &[http("github")]).unwrap(),
        );
        if c != Client::ClaudeDesktop {
            put(
                "remote-stdio",
                render(c, &remote_opts(), &[stdio("filesystem")]).unwrap(),
            );
        }
    }
    m
}

fn check_files(files: &BTreeMap<PathBuf, Snippet>) {
    let update = std::env::var_os("UPDATE_SNAPSHOTS").is_some();
    let mut stale = Vec::new();
    for (path, s) in files {
        if update {
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, &s.body).unwrap();
            continue;
        }
        match std::fs::read_to_string(path) {
            Ok(old) if old == s.body => {}
            _ => stale.push(path.display().to_string()),
        }
    }
    assert!(
        stale.is_empty(),
        "out of date (run with UPDATE_SNAPSHOTS=1 and review): {stale:#?}"
    );
}

#[test]
fn example_files_are_up_to_date() {
    check_files(&examples());
}

#[test]
fn snapshots_are_up_to_date() {
    let files = snapshots();
    check_files(&files);
    // No leftover snapshot of a variant that no longer exists.
    if std::env::var_os("UPDATE_SNAPSHOTS").is_none() {
        let dir = manifest().join("tests/snapshots/mcp-config");
        for e in std::fs::read_dir(&dir).unwrap() {
            let p = e.unwrap().path();
            assert!(
                files.contains_key(&p),
                "unexpected snapshot {}",
                p.display()
            );
        }
    }
}

/// Parses a snippet into a JSON value, whatever its format.
fn parse(s: &Snippet) -> Value {
    match s.format {
        Format::Json => serde_json::from_str(&s.body).unwrap(),
        Format::Yaml => serde_saphyr::from_str::<Value>(&s.body).unwrap(),
        Format::Toml => {
            let t: toml::Table = toml::from_str(&s.body).unwrap();
            serde_json::to_value(t).unwrap()
        }
        Format::Text => Value::Null,
    }
}

/// The `mcp-stdio` arguments of a wrapped server, checked against what the
/// command line accepts.
fn check_wrapper(bin: &str, args: &[Value], name: &str, opts: &Options) {
    let args: Vec<&str> = args.iter().map(|a| a.as_str().unwrap()).collect();
    assert_eq!(bin, opts.bin);
    assert_eq!(
        &args[..5],
        ["mcp-stdio", "--server", name, "--gateway", &opts.gateway]
    );
    let sep = args.iter().position(|a| *a == "--").unwrap();
    assert_eq!(&args[sep + 1..], STDIO_CMD);
    match &opts.token_file {
        Some(f) => assert_eq!(&args[5..sep], ["--token-file", f.as_str()]),
        None if opts.token_env == "UNDENIA_GATEWAY_TOKEN" => assert_eq!(sep, 5),
        None => assert_eq!(&args[5..sep], ["--token-env", opts.token_env.as_str()]),
    }
}

fn obj<'a>(v: &'a Value, path: &[&str]) -> &'a Value {
    let mut cur = v;
    for p in path {
        cur = cur.get(*p).unwrap_or_else(|| panic!("missing {p} in {v}"));
    }
    cur
}

/// Structural checks against each client's documented fields.
fn check_client(c: Client, opts: &Options, s: &Snippet, server: &ServerSpec) {
    let v = parse(s);
    let name = server.name.as_str();
    let url = format!("{}/mcp/{name}", opts.gateway);
    let env = &opts.token_env;
    let is_stdio = server.transport != Transport::Http;
    let token_from_env = opts.token_file.is_none();
    match c {
        Client::Codex => {
            let e = obj(&v, &["mcp_servers", name]);
            if is_stdio {
                check_wrapper(
                    e["command"].as_str().unwrap(),
                    e["args"].as_array().unwrap(),
                    name,
                    opts,
                );
                if token_from_env {
                    assert_eq!(e["env_vars"], serde_json::json!([env]));
                }
            } else {
                assert_eq!(e["url"], url);
                match &opts.token_file {
                    Some(f) => assert_eq!(
                        e["http_headers_helper"],
                        format!("{} mcp-headers --token-file {f}", opts.bin)
                    ),
                    None => assert_eq!(e["bearer_token_env_var"], env.as_str()),
                }
            }
        }
        Client::Goose => {
            let e = obj(&v, &["extensions", name]);
            assert_eq!(e["enabled"], true);
            assert_eq!(e["name"], name);
            if is_stdio {
                assert_eq!(e["type"], "stdio");
                check_wrapper(
                    e["cmd"].as_str().unwrap(),
                    e["args"].as_array().unwrap(),
                    name,
                    opts,
                );
            } else {
                assert_eq!(e["type"], "streamable_http");
                assert_eq!(e["uri"], url);
                assert_eq!(e["env_keys"], serde_json::json!([env]));
                assert_eq!(e["headers"]["Authorization"], format!("Bearer ${env}"));
            }
        }
        Client::Continue => {
            assert_eq!(v["schema"], "v1");
            assert!(v["version"].is_string() && v["name"].is_string());
            let e = &v["mcpServers"][0];
            assert_eq!(e["name"], name);
            let secret = format!("${{{{ secrets.{env} }}}}");
            if is_stdio {
                assert_eq!(e["type"], "stdio");
                check_wrapper(
                    e["command"].as_str().unwrap(),
                    e["args"].as_array().unwrap(),
                    name,
                    opts,
                );
                if token_from_env {
                    assert_eq!(e["env"][env.as_str()], secret);
                }
            } else {
                assert_eq!(e["type"], "streamable-http");
                assert_eq!(e["url"], url);
                assert_eq!(
                    e["requestOptions"]["headers"]["Authorization"],
                    format!("Bearer {secret}")
                );
            }
        }
        Client::ClaudeDesktop if !is_stdio => {
            assert!(s.body.contains(&url));
            assert!(s.body.contains("Authorization: Bearer"));
        }
        _ => {
            let (root, value_ref) = match c {
                Client::Vscode => ("servers", "${input:undenia-gateway-token}".to_owned()),
                Client::Opencode => ("mcp", format!("{{env:{env}}}")),
                Client::Zed => ("context_servers", TOKEN_PLACEHOLDER.to_owned()),
                Client::ClaudeCode | Client::Copilot => ("mcpServers", format!("${{{env}}}")),
                Client::Gemini => ("mcpServers", format!("${env}")),
                Client::Cursor | Client::Windsurf => ("mcpServers", format!("${{env:{env}}}")),
                _ => ("mcpServers", TOKEN_PLACEHOLDER.to_owned()),
            };
            let e = obj(&v, &[root, name]);
            if is_stdio {
                if c == Client::Opencode {
                    let cmd = e["command"].as_array().unwrap();
                    check_wrapper(cmd[0].as_str().unwrap(), &cmd[1..], name, opts);
                    assert_eq!(e["type"], "local");
                } else {
                    check_wrapper(
                        e["command"].as_str().unwrap(),
                        e["args"].as_array().unwrap(),
                        name,
                        opts,
                    );
                }
                let env_key = if c == Client::Opencode {
                    "environment"
                } else {
                    "env"
                };
                if token_from_env {
                    assert_eq!(e[env_key][env.as_str()], value_ref.as_str(), "{c:?}");
                } else {
                    assert!(e.get(env_key).is_none(), "{c:?}");
                }
            } else {
                let url_key = match c {
                    Client::Gemini => "httpUrl",
                    Client::Windsurf => "serverUrl",
                    _ => "url",
                };
                assert_eq!(e[url_key], url, "{c:?}");
                if c == Client::ClaudeCode && opts.token_file.is_some() {
                    assert!(e["headersHelper"].as_str().unwrap().ends_with(
                        "mcp-headers --token-file /home/dev/.config/undenia/gateway-token"
                    ));
                } else {
                    assert_eq!(
                        e["headers"]["Authorization"],
                        format!("Bearer {value_ref}"),
                        "{c:?}"
                    );
                }
                match c {
                    Client::ClaudeCode | Client::Vscode | Client::Copilot => {
                        assert_eq!(e["type"], "http")
                    }
                    Client::Cline => assert_eq!(e["type"], "streamableHttp"),
                    Client::Opencode => {
                        assert_eq!(e["type"], "remote");
                        assert_eq!(e["oauth"], false);
                    }
                    _ => assert!(e.get("type").is_none(), "{c:?}"),
                }
            }
            if c == Client::Vscode && (token_from_env || !is_stdio) {
                assert_eq!(v["inputs"][0]["id"], "undenia-gateway-token");
                assert_eq!(v["inputs"][0]["password"], true);
            }
            if c == Client::Gemini && (token_from_env || !is_stdio) {
                assert_eq!(
                    v["security"]["environmentVariableRedaction"]["allowed"],
                    serde_json::json!([env])
                );
            }
        }
    }
}

#[test]
fn every_snippet_parses_with_the_documented_fields() {
    for c in Client::ALL {
        for opts in [Options::default(), token_file_opts(), remote_opts()] {
            for server in [stdio("filesystem"), http("github")] {
                if server.transport == Transport::Http
                    && opts.token_file.is_some()
                    && !c.has_headers_helper()
                {
                    continue;
                }
                let s = render(c, &opts, std::slice::from_ref(&server)).unwrap();
                assert!(s.body.ends_with('\n'));
                check_client(c, &opts, &s, &server);
            }
        }
    }
}

#[test]
fn example_files_parse() {
    for (path, s) in examples() {
        let text = std::fs::read_to_string(&path).unwrap_or_default();
        let parsed = Snippet {
            body: text,
            ..s.clone()
        };
        if s.format != Format::Text {
            assert!(parse(&parsed).is_object(), "{}", path.display());
        }
    }
    // Every file of the directory is an example, the README or the CI kit.
    let dir = manifest().join("examples/mcp-clients");
    let known = examples();
    for e in std::fs::read_dir(&dir).unwrap() {
        let p = e.unwrap().path();
        let n = p.file_name().unwrap().to_str().unwrap();
        assert!(
            known.contains_key(&p) || n == "README.md" || n == "ci",
            "unexpected file {}",
            p.display()
        );
    }
    assert!(Path::new(&dir).join("README.md").exists());
}
