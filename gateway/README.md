# Undenia gateway

`undenia-gateway` sits between an AI agent and its model providers and MCP
servers. The agent talks to the gateway instead of the provider API; the
gateway forwards each call with the real provider key, and records every
model request and response and every MCP tool call as Undenia evidence:
events chained and signed with the gateway's own Ed25519 key, in the format of
[`spec/SPEC.md`](../spec/SPEC.md). It also enforces a per-tool policy on MCP
calls: allow, deny, or hold for a human approval.

```
agent ──(gateway token)──▶ undenia-gateway ──(provider key)──▶ OpenAI / Anthropic / Mistral / ...
                               │        └──(MCP)──────────────▶ MCP servers
                               └── signed events ──▶ local journal ──▶ ingestion (gRPC mTLS) or community server
```

- **LLM proxy**: OpenAI-compatible APIs (`/v1/chat/completions`, `/v1/responses`,
  and any other path), the Anthropic Messages API (`/v1/messages`), and a
  generic mode for other HTTP JSON APIs (which also reads the Gemini API's
  model from the path and its `usageMetadata`). Server-Sent Events streams are
  forwarded chunk by chunk, never buffered whole.
- **MCP proxy** built on the official [`rmcp`](https://crates.io/crates/rmcp)
  crate: Streamable HTTP servers proxied at `/mcp/<name>`, and stdio servers
  wrapped by `undenia-gateway mcp-stdio`.
- **Keys stay on the gateway**: agents hold a short-lived gateway token bound to
  their identity; requests without a valid token are refused. Provider keys
  come from environment variables or files (for example rendered by an OpenBao
  agent), are never logged, never returned to the agent and redacted from
  stored bodies.
- **Bodies are never inline**: events carry `body_sha256`; the bodies, with
  secrets redacted, are encrypted (AES-256-GCM) and stored apart, addressed by
  that hash. Deleting a body (GDPR erasure) leaves the chain intact.
- **Fail closed**: if an event cannot be recorded, the call is refused; if no
  human decides in time, the tool call is denied.
- **OpenTelemetry receiver**: applications that already export OpenTelemetry
  GenAI spans send them to `POST /v1/otlp/traces`; model and tool calls become
  declared events, with content hashed at reception.

## Quick start

```sh
cargo build --release -p undenia-gateway

# Generate the gateway's keys once and keep them in your secret store.
export UNDENIA_GATEWAY_SIGNING_KEY=$(undenia-gateway keygen)  # Ed25519 seed
export UNDENIA_GATEWAY_TOKEN_KEY=$(undenia-gateway keygen)    # agent tokens
export UNDENIA_GATEWAY_BODY_KEY=$(undenia-gateway keygen)     # body encryption
export UNDENIA_GATEWAY_ADMIN_TOKEN=$(undenia-gateway keygen)  # approvals API
export OPENAI_API_KEY=...        # real provider keys: only the gateway sees them
export ANTHROPIC_API_KEY=...

cp gateway/examples/gateway.yaml gateway/examples/policy.yaml /etc/undenia/
undenia-gateway check-config --config /etc/undenia/gateway.yaml
undenia-gateway serve --config /etc/undenia/gateway.yaml

# Issue a token for one agent (one hour).
undenia-gateway token --config /etc/undenia/gateway.yaml --agent coder-1 --name "Coding agent" --ttl 3600
```

The examples below use `http://127.0.0.1:8787` as the gateway address and
`$UNDENIA_TOKEN` as the token printed by `undenia-gateway token`. Each
upstream is reachable under its configured name: with the example
configuration, `/openai/...`, `/anthropic/...`, `/mistral/...`.

## Add an agent

The agent receives the gateway URL and its gateway token *in place of* the
provider URL and key. It never receives the provider key.

### Claude Code

Claude Code reads `ANTHROPIC_BASE_URL` and sends `ANTHROPIC_AUTH_TOKEN` as
`Authorization: Bearer` (or `ANTHROPIC_API_KEY` as `x-api-key`; the gateway
accepts both). Put them in `~/.claude/settings.json` so that background agents
use them too:

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8787/anthropic",
    "ANTHROPIC_AUTH_TOKEN": "<gateway token>",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  }
}
```

`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` turns off background traffic that
does not go through the gateway, which is useful when egress is restricted
(see [Prevent bypass](#prevent-bypass)). For tokens that rotate, an
`apiKeyHelper` command can print a fresh `undenia-gateway token`.
Check with `/status`: the `Anthropic base URL` line must show the gateway.

### Codex CLI

Declare the gateway as a model provider in `~/.codex/config.toml`; Codex reads
the token from the variable named by `env_key`:

```toml
model_provider = "undenia"

[model_providers.undenia]
name = "Undenia gateway"
base_url = "http://127.0.0.1:8787/openai/v1"
env_key = "UNDENIA_TOKEN"
wire_api = "responses"
```

### OpenAI and Anthropic SDKs (Python, TypeScript)

The official SDKs read their base URL from the environment:

```sh
export OPENAI_BASE_URL=http://127.0.0.1:8787/openai/v1
export OPENAI_API_KEY=$UNDENIA_TOKEN
export ANTHROPIC_BASE_URL=http://127.0.0.1:8787/anthropic
export ANTHROPIC_API_KEY=$UNDENIA_TOKEN
```

or explicitly: `OpenAI(base_url="http://127.0.0.1:8787/openai/v1", api_key=token)`,
`Anthropic(base_url="http://127.0.0.1:8787/anthropic", api_key=token)`.
The Claude Agent SDK passes its `env` option to the Claude Code process it
starts: set the two Claude Code variables above there.

### LangChain

`ChatOpenAI` and `ChatAnthropic` use the official SDKs, so the variables above
work. Explicitly:

```python
from langchain_openai import ChatOpenAI
from langchain_anthropic import ChatAnthropic

llm = ChatOpenAI(model="gpt-4o", base_url="http://127.0.0.1:8787/openai/v1", api_key=token)
claude = ChatAnthropic(model="claude-sonnet-4-5", base_url="http://127.0.0.1:8787/anthropic", api_key=token)
```

### CrewAI

```python
from crewai import LLM
llm = LLM(model="gpt-4o", base_url="http://127.0.0.1:8787/openai/v1", api_key=token)
```

or with environment variables: `OPENAI_API_BASE=http://127.0.0.1:8787/openai/v1`
and `OPENAI_API_KEY=<gateway token>`.

### n8n

In the **OpenAI** credential, set **API Key** to the gateway token and
**Base URL** to `http://<gateway>:8787/openai/v1` (the **OpenAI Chat Model**
node also has **Options → Base URL**, which overrides the credential). The
Anthropic credential has no base URL field: route Anthropic models through an
OpenAI-compatible upstream, or call `/anthropic/v1/messages` with the
**HTTP Request** node and an `x-api-key` header holding the gateway token.

### Cursor

Cursor sends model requests from its own servers, not from your machine, so a
local gateway address does not work: expose the gateway over HTTPS (behind
your reverse proxy, with TLS) and set **Cursor Settings → Models → Override
OpenAI Base URL** to `https://<gateway>/openai/v1` and the OpenAI API key to
the gateway token. Requests made with Cursor's own models do not go through
the gateway; record MCP tool calls with the MCP configuration below, and run
the Undenia sensor on the machine.

### MCP clients

`undenia-gateway mcp-config` prints the configuration for your MCP client, in
the client's own format (Claude Code, Claude Desktop, Codex CLI, Gemini CLI,
Cursor, VS Code, GitHub Copilot, Cline, Continue, Goose, OpenCode, Zed,
Windsurf). Copy-paste files for each client, tested in CI, are in
[`examples/mcp-clients/`](examples/mcp-clients/); the full guide is
[docs.undenia.com → MCP clients](https://docs.undenia.com/latest/en/guides/mcp-clients/).

**Local (stdio) servers** keep running on the agent's machine: the client
starts `undenia-gateway mcp-stdio`, which starts the real server as a child
process and asks the gateway to check and record every tool call. Give the
server's command after `--`:

```sh
undenia-gateway mcp-config --client claude-code --server filesystem \
  -- npx -y @modelcontextprotocol/server-filesystem /srv/work
```

```json
{
  "mcpServers": {
    "filesystem": {
      "type": "stdio",
      "command": "undenia-gateway",
      "args": ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
               "--", "npx", "-y", "@modelcontextprotocol/server-filesystem", "/srv/work"],
      "env": { "UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}" }
    }
  }
}
```

**Remote (Streamable HTTP) servers** are declared in the gateway
configuration (`mcp.servers`) and exposed at `http://127.0.0.1:8787/mcp/<name>`;
the client sends its gateway token as `Authorization: Bearer`. With
`--config`, the command takes the address from `listen` and checks that the
server is declared and that the host is in `mcp.allowed_hosts`:

```sh
undenia-gateway mcp-config --client codex --server github --config /etc/undenia/gateway.yaml
```

```toml
[mcp_servers.github]
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

Snippets never contain the token: they reference `UNDENIA_GATEWAY_TOKEN`
(`--token-env` to change it) with the client's own syntax. Claude Desktop,
Cline and Zed do not expand variables: their snippets hold `<gateway token>`
to replace, or use a token file. Claude Desktop reads only stdio servers from
its configuration file; its remote servers are custom connectors that
Anthropic's cloud reaches over public HTTPS. Gemini CLI hides variables whose
name contains `TOKEN` from MCP servers: its snippet lists the variable in
`security.environmentVariableRedaction.allowed`. If the gateway cannot be
reached, the wrapper refuses every tool call.

**Token rotation for long-running clients.** One token per client
installation (its agent identity); tokens expire (`auth.max_token_ttl_secs`).
A rotation job on a host that holds the token key writes a fresh token to the
client's token file, atomically and readable by its owner only:

```sh
# every 30 minutes (cron, systemd timer, Kubernetes CronJob)
undenia-gateway token --config /etc/undenia/gateway.yaml --agent laptop-alice --ttl 3600 \
  --out /home/alice/.config/undenia/gateway-token
```

- stdio servers: `mcp-config ... --token-file <path>` makes the wrapper read
  the file before each call (`mcp-stdio --token-file`), so the new token is
  used without restarting the client; a missing or expired token refuses the
  call;
- Streamable HTTP with Claude Code and Codex: `--token-file` produces a
  headers helper (`headersHelper`, `http_headers_helper`) that runs
  `undenia-gateway mcp-headers --token-file <path>` at each connection and
  prints `{"Authorization": "Bearer <token>"}`;
- other clients read the token when they connect: restart them (or reconnect
  the server) after a rotation, or give them a token that lasts the session.

`undenia-gateway token --format env` prints `UNDENIA_GATEWAY_TOKEN=<token>`
for an environment file, `--format header-json` the header JSON.

### Undenia SDKs (declared events)

The Python and TypeScript SDKs can send what the application *declares*
(LLM calls, MCP calls, approvals) to the gateway: set the SDK endpoint to the
gateway URL and `UNDENIA_TOKEN` to the gateway token. The gateway accepts
`POST /v1/declared` with `{"events":[...]}` (SDK envelope
`{"v":1,"type":"declared",...}`, at most 1,000 events), only `llm.*`, `mcp.*`
and `approval.*` kinds, and chains each event attributed to the token's agent,
with `data.source = "declared"` and the claimed `id`, `time`, `agent.id` and
`sdk` kept as `declared_id`, `declared_time`, `declared_agent_id` and `sdk`,
as the sensor does for its local SDK socket. Answers `202 {"accepted":n}`.

### OpenTelemetry traces (declared events)

Applications and frameworks that emit OpenTelemetry GenAI spans can send them
to the gateway instead of (or as well as) their usual backend:
`POST /v1/otlp/traces` (and `POST /v1/otlp/logs` for GenAI content sent as
log events) on the agent listener, OTLP/HTTP with protobuf
(`application/x-protobuf`) or JSON (`application/json`) bodies, optionally
gzip-compressed, authenticated with the gateway token. The same routes are
served as `/v1/otlp/v1/traces` and `/v1/otlp/v1/logs`, so that an exporter
given only a base endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT=.../v1/otlp`, Gemini
CLI's `otlpEndpoint`) works; metrics (`/v1/otlp/metrics`,
`/v1/otlp/v1/metrics`) are accepted and dropped. `otlp.grpc_listen` serves the
same over OTLP/gRPC (`TraceService`, `LogsService`, and `MetricsService`
accepted and dropped):

```sh
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:8787/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20$UNDENIA_TOKEN"
```

Spans following the GenAI semantic conventions (`gen_ai.*`, semconv 1.26 and
later, and OpenLLMetry's attributes), OpenInference or the Vercel AI SDK's
`ai.*` telemetry are mapped with one table per convention: model calls become
`llm.request` + `llm.response`, tool calls `mcp.call` + `mcp.result`, and agent
spans (`invoke_agent`...) name the `declared_agent_id` of their descendants.
Tool-specific tables cover Codex CLI (tool calls read from its
`codex.tool_result` span event and log record, `server` = `codex:local` or the
MCP server) and Gemini CLI (`llm_call` and built-in `tool_call` spans,
`server` = `gemini-cli:local`; its MCP tools are left to the MCP proxy) and
Bifrost (its virtual key is the `declared_agent_id`, its MCP client the
`server`) and agentgateway (its MCP target is the `server`). A
failed attempt of a fallback model (Pydantic AI's `model request attempt`) is
recorded as its own model call beside the call that answered. A tool span
with no arguments of its own falls back to its messages
(`gen_ai.input.messages` / `gen_ai.output.messages`, as Strands Agents for
Python before 1.51 sends them with the latest conventions).
Events are recorded like those of `/v1/declared` (attributed to the token's
agent, `data.source = "declared"`), with `via` = the resource's `service.name`
and `service.version`, `trace_id` and `span_id`. Prompts, messages, tool
arguments and results are reduced to SHA-256 at reception and never stored or
logged; only the identifiers of the mapping tables are copied. Answers follow
OTLP: `200` with `partial_success` for spans with invalid ids, `400`, `413`,
`415`, and `429`/`503` with `Retry-After`. Settings (`otlp:` in the
configuration): `enabled` (default `true`), `max_body_bytes` (4 MiB),
`max_decompressed_bytes` (16 MiB), `max_spans_per_request` (10,000),
`spans_per_minute` per token (60,000), `remembered_spans` (100,000, to skip
exporter retries and wrapper spans), `content` (`hash`, or `reject` to refuse
spans carrying content). Mapping, compatibility table and limits:
[OpenTelemetry guide](https://docs.undenia.com/guides/otel/) and
[`design/0002-otel-receiver.md`](../design/0002-otel-receiver.md).

## MCP policy and approvals

The policy is a YAML file (`mcp.policy_file`), validated at startup; unknown
fields, unknown actions and malformed patterns are errors. See
[`examples/policy.yaml`](examples/policy.yaml):

```yaml
version: 1
default: allow
servers:
  github:
    default: allow
    tools:
      "delete_*": deny
      merge_pull_request: require_approval
```

Resolution: exact tool name, then the longest `prefix*` pattern, then the
server default, then the global default. A denied call returns a tool error to
the agent and never reaches the server.

`require_approval` holds the call, records `approval.requested`, and waits for
a decision on the **administration API** (`admin_listen`, bearer
`admin.token`; agent tokens are refused there):

```sh
curl -H "Authorization: Bearer $UNDENIA_GATEWAY_ADMIN_TOKEN" http://127.0.0.1:8788/v1/approvals
curl -X POST -H "Authorization: Bearer $UNDENIA_GATEWAY_ADMIN_TOKEN" -H 'content-type: application/json' \
     -d '{"decision":"approve","approver":"alice@example.com","reason":"planned migration"}' \
     http://127.0.0.1:8788/v1/approvals/<request_id>
```

The pending list shows the tool, the agent and the arguments with secrets
redacted. If `approvals.webhook` is set, each request is also POSTed there as
`{"type":"approval.requested","approval":{...}}` with headers
`x-undenia-timestamp` and `x-undenia-signature: sha256=<hex>`, the
HMAC-SHA256 of `<timestamp>.<body>` with the webhook secret; the receiver
(console, Slack or Teams bot) answers through the administration API. The
decision and the approver are recorded in `approval.decided`. Without a
decision before `approvals.timeout_secs`, the call is denied
(`timeout_denied`); beyond `approvals.max_pending` waiting calls, new ones are
denied at once (`overload_denied`).

`GET /healthz` (process alive) and `GET /readyz` (recorder accepting events)
are public on both listeners; `undenia-gateway run` is an alias of `serve`.

`GET /v1/identity` on the administration API returns the gateway's sensor
identifier and public key, to register it with the platform or to build the
`--keys` file of `undenia-verify`.

## Evidence

The gateway is a sensor of its own: it has a sensor identifier (created in
`data_dir/sensor_id`) and signs checkpoints with its key at least every 1,000
events or 10 seconds, and at shutdown. Events (SPEC §6):

| Kind | `data` |
| --- | --- |
| `sensor.started` / `sensor.stopped` | `version`, `host`, `os` |
| `llm.request` | `provider`, `model`, `request_id`, `body_sha256`, `body_bytes`, `body_stored`, `body_redactions`, `tokens_in` (0), `tokens_out` (0), `upstream`, `endpoint`, `method`, `stream` |
| `llm.response` | same identifiers, `body_sha256` of the response, `tokens_in`, `tokens_out` from the provider's `usage` (also in streams), `status`, `outcome` (`complete`, `aborted`, `upstream_error`, `upstream_timeout`, `idle_timeout`), `latency_ms`, `upstream_response_id` |
| `mcp.call` | `server`, `tool`, `call_id`, `args_sha256`, `args_bytes`, `args_stored`, `policy` |
| `mcp.result` | `server`, `tool`, `call_id`, `args_sha256`, `result_sha256`, `status` (`ok`, `tool_error`, `upstream_error`, `input_required`, `blocked`), `duration_ms` |
| `approval.requested` | `request_id`, `action` (`mcp:<server>/<tool>`), `approver` (empty), `decision` (`pending`), `call_id`, `args_sha256`, `timeout_secs` |
| `approval.decided` | `request_id`, `action`, `approver`, `decision` (`approved`, `denied`, `timeout_denied`, `overload_denied`), `reason`, `call_id` |
| `sensor.gap` | `from_seq`, `to_seq`, `reason` (`send_buffer_overflow`) |

`agent` is the identity in the gateway token. Endpoints are recorded without
their query string.

**Bodies.** Before hashing and storage, secrets are replaced by
`[REDACTED:<rule>]`: built-in rules (cloud and Git tokens, provider keys,
JWTs, private keys, bearer tokens, password assignments), your own rules
(`recording.redaction.rules`), and always the configured provider keys. The
chained hash is the hash of the stored, redacted body, so anyone holding the
blob can check it. Response bodies larger than `limits.max_capture_bytes` are
forwarded and hashed but not stored (`body_truncated: true`). With
`store_bodies: false`, only hashes are kept. Bodies are never stored in clear.

**Local journal and buffer.** Every line is appended to
`data_dir/journal/current.jsonl` (rotated, with the last checkpoint repeated
at the top of each new file so that pruned journals still verify).
`undenia-gateway export` writes it as an export that `undenia-verify` checks.
Lines wait in a bounded memory queue (`recording.buffer_max_lines`) for the
sink; if the sink stays down and the queue overflows, the oldest lines are
dropped from the queue (they stay in the journal) and a `sensor.gap` event
records the loss in the chain.

**Sinks.**

- `grpc`: `undenia.v1.Ingest/Send` from
  [`spec/proto/undenia/v1/event.proto`](../spec/proto/undenia/v1/event.proto),
  TLS with a client certificate (mTLS) and a pinned CA. A batch is
  acknowledged only when `stored_seq` covers it.
- `http`: `POST <url>` with `Content-Type: application/x-ndjson`, one canonical
  JSON line per event or checkpoint, `Authorization: Bearer <token>` and
  `x-undenia-sensor: <sensor id>`; any 2xx acknowledges the batch. This is the
  contract expected from the community server's ingestion endpoint.

Failed sends are retried with exponential backoff (up to 30 s).

## Prevent bypass

The gateway can only record what goes through it. Make it the only way out:

1. **Egress deny**: agents must not reach provider APIs directly. Only the
   gateway may. Examples:
   [`deploy/firewall/nftables.conf`](deploy/firewall/nftables.conf) and
   [`deploy/firewall/iptables.sh`](deploy/firewall/iptables.sh) (host: only the
   gateway's system user may reach provider addresses; others get a logged
   reset), [`deploy/kubernetes/networkpolicy.yaml`](deploy/kubernetes/networkpolicy.yaml)
   (agents may only reach DNS and the gateway; the gateway alone reaches
   HTTPS, restricted to provider domains with Cilium).
2. **No provider keys on agent machines**: only gateway tokens, short-lived.
   A leaked token expires; a leaked provider key does not.
3. **Run the Undenia sensor** next to the agent: a direct connection attempt to
   a provider shows up as `net.connect`, and the gap between the agent's
   claims and what the gateway recorded is visible.
4. **Separate users**: run the gateway under its own system user (or pod), so
   the agent cannot read its keys, its journal or its configuration.
5. **MCP servers only through the gateway**: the same egress rules apply to
   remote MCP servers (only the gateway reaches them, and only the gateway
   holds their credentials in `mcp.servers`). For local servers, distribute
   the client configuration centrally where the client allows it (Claude Code
   managed MCP settings, Codex administrator `requirements.toml`, VS Code and
   Copilot organization policies) so that users cannot replace the wrapper
   by the bare server; the sensor shows an MCP server process whose parent is
   not `undenia-gateway mcp-stdio`.

## Security decisions

- Agent tokens: `ugw1.<claims>.<HMAC-SHA256>`, bound to an agent id, maximum
  lifetime enforced at verification (`auth.max_token_ttl_secs`), key rotation
  with `previous_token_key`. The token is accepted in `Authorization: Bearer`,
  `x-api-key`, `api-key` or `x-goog-api-key`, and never forwarded upstream.
- Credentials, cookies, hop-by-hop and forwarding headers from the agent are
  dropped; the upstream gets only the configured key. Response headers that
  carry credentials or cookies, or any value containing a provider key, are
  removed before reaching the agent.
- Upstream URLs keep the configured scheme, host and port whatever the request
  path; path traversal is refused. HTTPS is required except to loopback.
  Redirects are not followed.
- Limits: request size (413), per-agent token bucket (429 with `Retry-After`),
  global concurrency (503), connection, response-header and stream-idle
  timeouts (504).
- The administration API listens on its own address, with its own token
  compared in constant time. Approver identity is the value reported by the
  administration client; signed approvals are planned.
- Secrets are zeroized in memory, never in `Debug` output or logs; the gateway
  refuses to start without a body key when bodies are stored.
- TLS uses rustls with aws-lc-rs, preferring hybrid post-quantum key exchange.
- If the journal disappears while the identity remains, the gateway starts a
  new sensor identity rather than restarting a chain at `seq 0` (no fork).

## Docker and Kubernetes

```sh
docker build -f gateway/Dockerfile -t undenia-gateway .
docker run --read-only -v undenia-gw:/var/lib/undenia-gateway \
  -v $PWD/gateway.yaml:/etc/undenia/gateway.yaml:ro --env-file gateway.env \
  -p 127.0.0.1:8787:8787 undenia-gateway
```

The image is distroless and runs as uid 65532 without a shell. In the
container, set `listen: 0.0.0.0:8787` and `admin_listen: 0.0.0.0:8788` and
publish only what each side needs. A minimal hardened deployment is in
[`deploy/kubernetes/gateway.yaml`](deploy/kubernetes/gateway.yaml). Run one
replica per gateway identity: each replica owns one chain.

## Limits and known gaps

- Remote MCP servers are reached over one shared upstream session per server,
  whatever the number of agents; servers that keep per-session state should be
  wrapped per agent with `mcp-stdio` instead.
- Server-to-client MCP requests (sampling, elicitation) and server
  notifications are not forwarded yet.
- `tokens_in` and `tokens_out` come from the provider's `usage` fields (the
  Gemini API's `usageMetadata`, output including thinking tokens); for
  OpenAI streams, the client must request `stream_options.include_usage`.
- The result reported by the stdio wrapper is declared by the wrapper process,
  which runs as the agent's user.
- OpenTelemetry spans are declared after the fact by the application, and
  sampled-out spans are never exported: use `parentbased_always_on` for GenAI
  traces.

## Development

```sh
CARGO_BUILD_JOBS=1 cargo test -p undenia-gateway
cargo clippy -p undenia-gateway --all-targets -- -D warnings
```

Integration tests start fake OpenAI and Anthropic upstreams (with SSE), a fake
MCP server and the real gateway, then verify the exported chain with
`undenia-format` (`Status::Intact`). The stdio wrapper test needs `python3`.

The crate depends on `undenia-format` from this workspace
(`spec/rust`), currently developed on the `feat/format-verifier` branch.
