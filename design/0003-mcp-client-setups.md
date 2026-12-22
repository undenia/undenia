# 0003 — MCP client setups through undenia-gateway

- Status: Draft
- Authors: The Undenia Authors
- Discussion: pull request for #52 (parent: connector shortlist, RFC #19)

## Summary

`undenia-gateway` already proxies Streamable HTTP MCP servers (`/mcp/<name>`) and wraps stdio servers (`undenia-gateway mcp-stdio`), recording every tool call as signed `mcp.call` / `mcp.result` events and enforcing the tool policy. This design adds what an MCP client user needs to use it without reading the gateway's source: a `mcp-config` command that prints the exact configuration entry for thirteen client formats, token files for long-running clients (`mcp-stdio --token-file`, `mcp-headers`, `token --out`), one tested example file per client, a CI that runs every generated configuration end to end and real headless clients against a scripted model, documentation in three languages, and a prepared entry for the official MCP registry. Nothing changes in the evidence: the events are the gateway's existing ones.

## Motivation

Teams use MCP servers from many clients (coding agents, IDE assistants, desktop apps). Each client has its own configuration file, field names, variable syntax and quirks; the gateway's README showed three of them. A wrong field (`url` instead of `httpUrl`, a token that never reaches the server) silently bypasses the gateway, or breaks the client. The story asks for copy-paste setups that stay right when clients change, and for a listing in the MCP registry.

## Design

### Two paths, unchanged

| Server | Path | Who records |
| --- | --- | --- |
| Local, stdio | client → `undenia-gateway mcp-stdio --server <n> -- <command>` → real server (child process) | the gateway daemon, asked by the wrapper before each call (policy, approval, `mcp.call`) and after it (`mcp.result`) |
| Remote, Streamable HTTP | client → `<gateway>/mcp/<n>` (bearer: gateway token) → server declared in `mcp.servers` | the gateway daemon, which sees the call and the result |

### `undenia-gateway mcp-config`

```
undenia-gateway mcp-config --client <client> --server <name>
    [--config gateway.yaml] [--gateway URL] [--token-env NAME] [--token-file PATH]
    [--bin PATH] [-- <stdio server command>...]
```

- With a command after `--`: a stdio entry that runs the wrapper. Without: a Streamable HTTP entry for `<gateway>/mcp/<name>`.
- `--config` gives the default gateway URL (from `listen`; a wildcard address becomes `127.0.0.1` with a note), checks that a Streamable HTTP server is declared in `mcp.servers` (error listing the declared names otherwise) and warns when the URL's host is not in `mcp.allowed_hosts` (the gateway would refuse it: DNS rebinding protection).
- The snippet goes to stdout, the destination file and remarks to stderr (`# ...`), so `> file` captures only the configuration.
- Code: `gateway/src/mcp_config.rs` (rendering, no I/O except `run_cli`), `gateway/src/token_file.rs`; `main.rs` only declares the subcommands. The workspace's `serde_json` sorts keys and must not get `preserve_order` (canonical JSON elsewhere), so the module has a minimal ordered document model with JSON, YAML (every string double-quoted: no YAML 1.1 surprises such as `on`, `no`) and TOML writers.
- Never a token in the output: a reference with the client's own syntax, a token file, or a placeholder.

### Client formats (verified 22 December 2026)

Each format was checked against the client's documentation (fetched on the date above) and, where published, its JSON schema or its source. "Version" is the release current on that date, the one the CI's `pinned` job runs; the weekly `latest` job runs the newest release.

| Client (`--client`) | File, root key | stdio entry | Streamable HTTP entry | Token | Source, version |
| --- | --- | --- | --- | --- | --- |
| Claude Code (`claude-code`) | `.mcp.json` / `claude mcp add-json`, `mcpServers` | `type: "stdio"`, `command`, `args`, `env` | `type: "http"`, `url`, `headers` or `headersHelper` | `${VAR}` (also `${VAR:-default}`) in command, args, env, url, headers | code.claude.com/docs/en/mcp; npm `@anthropic-ai/claude-code` 2.1.355 |
| Claude Desktop (`claude-desktop`) | `claude_desktop_config.json`, `mcpServers` | `command`, `args`, `env` | not in the file: custom connector (UI), reached from Anthropic's cloud over HTTPS 443, API key as `Authorization: Bearer` | none: placeholder or token file | modelcontextprotocol.io/docs/develop/connect-local-servers; support.claude.com article 11175166 |
| Codex CLI (`codex`) | `~/.codex/config.toml`, `[mcp_servers.<n>]` | `command`, `args`, `env_vars` (Codex passes only a few variables to stdio servers) | `url`, `bearer_token_env_var` or `http_headers_helper` | variable names only | developers.openai.com/codex/mcp (now learn.chatgpt.com/docs/extend/mcp); schema developers.openai.com/codex/config-schema.json; npm `@openai/codex` 0.179.0 |
| Gemini CLI (`gemini`) | `settings.json`, `mcpServers` | `command`, `args`, `env` | `httpUrl`, `headers` | `$VAR` / `${VAR}`; **variables whose name matches TOKEN, KEY, SECRET… are hidden** unless listed in `security.environmentVariableRedaction.allowed` (source: `packages/core/src/services/environmentSanitization.ts`) | geminicli.com/docs/tools/mcp-server/; schema `schemas/settings.schema.json`; npm `@google/gemini-cli` 0.74.1 |
| Cursor (`cursor`) | `~/.cursor/mcp.json`, `mcpServers` | `type: "stdio"`, `command`, `args`, `env` | `url`, `headers` | `${env:VAR}` in command, args, env, url, headers | cursor.com/docs/context/mcp (served on 22 December 2026 by a redirect to docs.grok.com/build/agents-window/mcp, same format) |
| VS Code (`vscode`) | `.vscode/mcp.json`, `servers` + `inputs` | `type: "stdio"`, `command`, `args`, `env` | `type: "http"`, `url`, `headers` | `${input:undenia-gateway-token}` (`promptString`, `password: true`, kept in secret storage) | code.visualstudio.com/docs/copilot/reference/mcp-configuration |
| GitHub Copilot portable (`copilot`) | `.mcp.json`, `~/.copilot/mcp-config.json`, `mcpServers` | `command`, `args`, `env` | `type: "http"`, `url`, `headers` | `${VAR}` / `${VAR:-default}` (bare `$VAR` is literal) | same page; VS Code labels the `servers` files "deprecated" in its guided flow (no date) |
| Cline (`cline`) | `cline_mcp_settings.json`, `mcpServers` | `command`, `args`, `env`, `disabled` | `type: "streamableHttp"` (omitted = legacy SSE), `url`, `headers` | none: placeholder or token file | docs.cline.bot/mcp/configuring-mcp-servers |
| Continue (`continue`) | `.continue/mcpServers/*.yaml` (`name`, `version`, `schema: v1`, `mcpServers` list) | `type: stdio`, `command`, `args`, `env` | `type: streamable-http`, `url`, `requestOptions.headers` | `${{ secrets.VAR }}` | docs.continue.dev/customize/deep-dives/mcp; source `packages/config-yaml/src/schemas/mcp/index.ts` |
| Goose (`goose`) | `~/.config/goose/config.yaml`, `extensions` | `type: stdio`, `cmd`, `args`, `env_keys` | `type: streamable_http`, `uri`, `env_keys`, `headers` | `env_keys` (environment or keyring), `$VAR` in headers (source: `crates/goose/src/agents/extension.rs`, test `http_env_key_and_header_substitution`) | block.github.io/goose/docs |
| OpenCode (`opencode`) | `opencode.json`, `mcp` | `type: "local"`, `command` (array), `environment`, `enabled` | `type: "remote"`, `url`, `headers`, `oauth: false`, `enabled` | `{env:VAR}` | opencode.ai/docs/mcp-servers/; schema opencode.ai/config.json; npm `opencode-ai` 1.19.6 |
| Zed (`zed`) | `settings.json`, `context_servers` | `command`, `args`, `env` | `url`, `headers` | none documented: placeholder or token file | zed.dev/docs/ai/mcp |
| Windsurf (`windsurf`) | `~/.codeium/windsurf/mcp_config.json` (or `~/.config/devin/mcp_config.json` for Cascade), `mcpServers` | `command`, `args`, `env` | `serverUrl`, `headers` | `${env:VAR}` in command, args, env, serverUrl, url, headers | docs.windsurf.com/windsurf/cascade/mcp (now docs.devin.ai/windsurf/plugins/cascade/mcp) |

Format choices:

- **OpenCode**: the hosted schema already describes a "V2" layout (`mcp.servers.<n>`, `disabled`), while the released 1.19.6 reads `mcp.<n>` with `enabled`. The snippet uses the released layout, which the hosted schema still accepts (marked deprecated). The weekly schema check will tell when it stops being accepted.
- **VS Code**: two clients, because two formats coexist. `vscode` (`.vscode/mcp.json`) works in every current VS Code and keeps the token in the secret storage; `copilot` is the portable format of the Copilot harness and the Copilot CLI.
- **Gemini CLI**: `httpUrl` (accepted by every version) rather than the newer `url` + `type: "http"`.
- **Claude Code** stdio: explicit `type: "stdio"` (an entry without `type` is also stdio).

### Settled points of the story

**Which clients support custom headers for Streamable HTTP (token), and which need the stdio wrapper?** Every client except Claude Desktop sends custom headers to a Streamable HTTP server: Claude Code, Codex (`bearer_token_env_var`, `http_headers`), Gemini CLI, Cursor, VS Code, Copilot, Cline, Continue (`requestOptions.headers`), Goose, OpenCode, Zed, Windsurf. Claude Desktop's configuration file only starts stdio servers; its remote connectors are configured in the UI, reached from Anthropic's cloud (a gateway on `127.0.0.1` cannot work), and support an API key sent as `Authorization: Bearer`. The stdio wrapper is therefore needed only for Claude Desktop with a local server, and for local servers in general. Clients without variable interpolation (Claude Desktop, Cline, Zed) get a placeholder, and the documentation points them to `--token-file`, which keeps the token out of their configuration file for stdio servers.

**How to keep the snippets right when clients change their config format?** Four layers, all in `.github/workflows/integrations-mcp.yml`:

1. Snapshot tests (`gateway/tests/mcp_config_snapshots.rs`): every client × variant (stdio, HTTP, token file, remote gateway with a custom variable) and the example files must match the generator; each snippet parses (JSON, TOML, YAML) and has the fields its client documents.
2. Published schemas (`gateway/examples/mcp-clients/ci/check_configs.py`): the snippets for Codex, Gemini CLI and OpenCode are validated against the schemas downloaded from their official locations at each run, and the registry entry against the registry schema. Weekly runs open an issue (`connector: mcp`) when a client drops the format.
3. Every configuration end to end (`ci/e2e.py`): each snippet is read the way the client reads it (`ci/client_configs.py`: interpolation syntax, which variables reach a stdio server, headers helpers, Gemini's redaction), then the server is started or reached exactly as written and called with the MCP Python SDK through the gateway. A snippet that does not deliver the token fails.
4. Real clients (`ci/real_clients.py`): Claude Code, Codex CLI, Gemini CLI, OpenCode and Goose, at the pinned versions and at the latest release, run headless with the generated configuration against a scripted local model (`ci/fake_llm.py`: OpenAI Chat Completions and Responses, Anthropic Messages, Gemini), call a tool through the gateway, and the export is verified.

Clients without a headless mode or a custom model endpoint (Claude Desktop, Cursor, VS Code, Cline, Zed, Windsurf, Continue's IDE extensions) are covered by layers 1 and 3 only. Continue has a CLI (`cn`), but its headless mode needs a Continue account or hub configuration; not attempted.

**Lowest supported versions.** The CI runs the versions current when the snippets were written (table above) and the latest. Older releases were not tested; known lower bounds: Claude Code's `headersHelper`, Codex's `env_vars` and `http_headers_helper`, Gemini's `security.environmentVariableRedaction.allowed` and OpenCode's `oauth: false` are recent fields. A user on an older release should get an error from their client (unknown field or failed connection), which the documentation tells them to read as "upgrade".

**Captured payloads.** No connector payloads exist: the clients speak plain MCP to the gateway. The fixtures are the snippets themselves (snapshots) and the requests the real clients send to the scripted model (`llm-requests.jsonl` in the CI work directory, kept on failure); they show each client's tool naming (`mcp__<server>__echo`, `mcp_<server>_echo`, `<server>_echo`, Codex namespaces).

### Token rotation for long-running clients

Gateway tokens are HMAC tokens bound to an agent and expire (`auth.max_token_ttl_secs`, at most 24 h by default). Issuing a token needs the token key, which must never sit on the client's machine. So rotation is a push:

- `undenia-gateway token ... --out <file>` (on a host that holds the key: cron, systemd timer, Kubernetes CronJob, an OpenBao agent template) writes the token atomically (temporary file + rename, mode 0600 on Unix). `--format env` prints `NAME=<token>` for environment files, `--format header-json` the header object.
- `mcp-stdio --token-file <file>` reads the file before each call it reports. A rotated token is used from the next call on, without restarting the client. A missing, malformed or expired token refuses the call at once (fail closed), with the session kept alive.
- `undenia-gateway mcp-headers --token-file <file>` prints `{"Authorization":"Bearer <token>"}`, the output expected from Claude Code's `headersHelper` and Codex's `http_headers_helper`; both run it at each connection (Claude Code also on a 401). It refuses an expired token (decoded from the claims, without the key) so that the client reports an authentication error rather than a confusing failure.
- Other clients read the token at connection time: restart or reconnect after a rotation, or issue a token for the working session. `mcp-config --token-file` refuses Streamable HTTP for those clients rather than producing a configuration that would not rotate.

### Identity

One gateway token per client installation, with its own agent id (`--agent laptop-alice`, `--agent ci-runner-3`). The gateway attributes every event to the token's agent (`agent.id`, `agent.name`, token id); the stdio wrapper's local identity is ignored by the daemon. The e2e checks the attribution for every client and across a rotation.

### Mapping (SPEC §6)

| Source | Undenia kind | Notes |
| --- | --- | --- |
| tool call through the proxy or the wrapper | `mcp.call` | `server`, `tool`, `call_id`, `args_sha256`, `args_bytes`, `args_stored`, `policy` (existing) |
| its result | `mcp.result` | `result_sha256`, `status` (`ok`, `tool_error`, `upstream_error`, `input_required`, `blocked`), `duration_ms` (existing) |
| `require_approval` tools | `approval.requested`, `approval.decided` | existing |

These are observed events signed by the gateway, not declared ones: there is no connector process and nothing new in the format.

### Failure behaviour

The gateway is fail-closed by design: a call that cannot be checked and recorded is refused (tool error to the client), never forwarded unrecorded. The client itself is not broken or slowed: the wrapper answers at once when the gateway is unreachable or the token is missing (tested: refusal in well under 10 s, the MCP session stays usable), and every other MCP request (listing tools, resources, prompts) goes through untouched. This differs from the SDK connectors' default mode (never block the host) on purpose: the gateway is the enforcement point of the tool policy.

### Packaging

- Docs and `undenia-gateway` releases (the commands ship with the binary). No new package.
- `gateway/examples/mcp-clients/`: one file per client, generated, tested; `ci/` holds the uv project of the test kit (`uv.lock`; licenses MIT, BSD, Apache-2.0, MPL-2.0, PSF-2.0; the clients installed by the real-client job are not locked in the repository, Claude Code being proprietary).
- MCP registry: `gateway/server.json` (schema 2025-12-11) as `io.github.undenia/undenia-gateway`, an OCI package `ghcr.io/undenia/undenia-gateway:<version>` with the Streamable HTTP transport, the required secrets as secret environment variables and the bearer token as a secret header. `gateway/Dockerfile` carries the ownership label `io.modelcontextprotocol.server.name`. Publishing needs a maintainer (below).

## Security considerations

- Tokens never appear in snippets, URLs, command lines or the chain (tested: the e2e searches the export for every client's token). The only way a token lands in a file is the placeholder replaced by the user for Claude Desktop, Cline and Zed, documented with "keep the file private" and the token-file alternative.
- Token files are written 0600 and replaced atomically; the reader trims whitespace, caps the size and accepts only a `ugw1.` token. The headers helper path is shell-quoted in generated configurations; paths with quotes or newlines are refused.
- Gemini CLI's redaction exists to keep secrets away from MCP servers; allowing `UNDENIA_GATEWAY_TOKEN` exposes only that variable, to the wrapper (stdio) or to the header (HTTP), which is its purpose.
- Clients that need a token in their own configuration (Claude Desktop connectors) send it from the vendor's cloud: the gateway must be published over HTTPS, with its own allow list and the token's short lifetime as the main protections. Documented.
- Bypass: a user who edits the client configuration can run the bare server. Mitigations are documented (central client configuration where available, egress rules for remote servers, the sensor seeing an MCP server whose parent is not the wrapper); none is enforced by this change.
- Arguments and results: unchanged gateway behaviour (hashed in the chain; redacted and encrypted bodies apart, or hash only).

## Alternatives

- **A stdio→HTTP bridge in the wrapper** (`mcp-stdio` connecting to `/mcp/<n>`), to give Claude Desktop and clients without headers access to remote servers. Not needed for any client but Claude Desktop, whose remote connectors cover the case; would add a second recording path. Left as a possible follow-up.
- **Token issuance endpoint on the gateway** (clients fetch a fresh token with a long-lived credential). Turns a short-lived secret into a long-lived one on the client; the push model keeps the key and the long-lived credential on the trusted side.
- **Templates in the documentation only.** They drift silently; the generator plus snapshots, schemas and end-to-end runs catch drift.
- **`serde_json` with `preserve_order`** for readable key order: feature unification would change canonical JSON in other crates of the workspace.

## Open questions

- Continue's CLI (`cn`) headless runs without an account: possible with a local `config.yaml`? Not attempted.
- Should Codex snippets set `required = true` (Codex refuses to start if the wrapper cannot start, and waits for the server before the first request)? The real-client test sets it; the snippet leaves the choice to the user.
- MCP registry listing as a "gateway/proxy": the registry has no category field today; the description says it. Listing name `io.github.undenia/undenia-gateway` (GitHub OIDC) or `com.undenia/gateway` (DNS proof): maintainer's choice.
