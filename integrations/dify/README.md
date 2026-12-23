# Dify through undenia-gateway

[![Tested with Dify 1.10.0 to latest](https://img.shields.io/badge/tested%20with%20Dify-1.10.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#dify) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-dify.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-dify.yml?query=event%3Aschedule)

Record every model call and every MCP tool call of your [Dify](https://github.com/langgenius/dify)
apps (agents, chatflows, workflows) as signed Undenia evidence, without
changing how your team builds in Dify.

There is nothing to install in Dify. Dify already calls OpenAI-compatible model
endpoints and MCP servers; this folder points both at
[`undenia-gateway`](../../gateway/README.md), which forwards each call and
records it, chained and signed with its own key. Optionally, Dify's own
OpenTelemetry trace provider (Dify 1.20 or newer) sends each app's traces to
the gateway too, which records them as declared events naming the app:

```
Dify api / worker / plugin daemon
  ├─ model calls (OpenAI-API-compatible provider) ─▶ undenia-gateway /openai/v1 ─▶ model provider
  ├─ MCP tools (Streamable HTTP) ──────────────────▶ undenia-gateway /mcp/<name> ─▶ MCP server
  └─ traces (OpenTelemetry provider, optional) ────▶ undenia-gateway /v1/otlp/traces
```

| File | What it is |
| --- | --- |
| [`configure_dify.py`](configure_dify.py) | configures a Dify workspace through its console API: model, MCP servers, traces, `check` for bypasses |
| [`examples/compose/`](examples/compose/) | adds the gateway to Dify's own Docker Compose deployment (`docker-compose.undenia.yaml`, `gateway.yaml`, `setup.sh`, `token.sh`) |
| [`examples/compose/ci/`](examples/compose/ci/) | the CI run against a real Dify: fake provider, MCP server, an agent app, export checks |
| [`e2e/run.py`](e2e/run.py) | the local end-to-end check: Dify's own plugin and trace provider code against the gateway, no Docker |

Tested with Dify **1.10.0** (lowest supported; traces from **1.20.0**),
**1.21.0**, and the latest release every week, with the OpenAI-API-compatible
plugin pinned in [`dify-versions.txt`](examples/compose/ci/dify-versions.txt)
and its latest release.

## Quick start (Docker Compose)

From a checkout of this repository, with Dify's repository next to it:

1. Generate the gateway keys and a token for the Dify workspace. Put your
   model provider key in the environment first: only the gateway sees it.

   ```sh
   cd integrations/dify/examples/compose
   export OPENAI_API_KEY=...
   ./setup.sh                 # writes undenia.env and dify-token.env (never commit them)
   ```

   Edit `gateway.yaml`: your MCP servers under `mcp.servers` (or remove the
   block), other model upstreams if you use them.

2. Add the gateway to Dify's deployment. In Dify's `docker/.env`:

   ```sh
   UNDENIA_DIR=/path/to/undenia/integrations/dify/examples/compose
   COMPOSE_FILE=docker-compose.yaml:/path/to/undenia/integrations/dify/examples/compose/docker-compose.undenia.yaml
   ```

   then `docker compose up -d` from Dify's `docker/` folder, as usual. The
   override adds the `undenia-gateway` service on Dify's network and lets Dify's
   SSRF proxy reach it (`SSRF_PROXY_ALLOW_PRIVATE_DOMAINS=undenia-gateway`:
   since Dify 1.15 the proxy refuses private addresses).

3. Point Dify at the gateway (any machine that reaches Dify's console; the
   script uses the standard library only):

   ```sh
   set -a; . ./dify-token.env; set +a          # UNDENIA_TOKEN
   export DIFY_URL=http://localhost DIFY_EMAIL=admin@example.com
   read -rs DIFY_PASSWORD && export DIFY_PASSWORD
   python3 ../../configure_dify.py model --model gpt-4o-mini --set-default
   python3 ../../configure_dify.py mcp --server notes
   python3 ../../configure_dify.py check
   ```

   `model` installs the **OpenAI-API-compatible** model provider from the Dify
   Marketplace if missing (the version pinned by `--plugin`) and adds the
   model with API base URL `http://undenia-gateway:8787/openai/v1` and the
   gateway token as API key. `mcp` adds the MCP server `notes` of the gateway's
   `mcp.servers`, at `http://undenia-gateway:8787/mcp/notes` with the header
   `Authorization: Bearer <token>`. `check` exits with status 1 and lists the
   model providers and MCP servers that call something else than the gateway.

4. Build as usual: pick the model in your apps, add the MCP server's tools to
   agents and workflows.

Not using Docker Compose? Run the gateway where Dify's API, worker and plugin
daemon reach it, give `--gateway <its URL>` to `configure_dify.py`, and allow
its host in Dify's SSRF proxy.

## By hand, in Dify's console

| Dify setting | Value |
| --- | --- |
| Settings → Model Provider → install **OpenAI-API-compatible** → Add Model | Model Name: the upstream's model; API Key: the gateway token; API endpoint URL: `http://undenia-gateway:8787/openai/v1`; Function calling: Tool Call; Stream function calling: Support |
| Tools → MCP → Add MCP Server (HTTP) | Server URL: `http://undenia-gateway:8787/mcp/<name>`; Server identifier: `<name>`; Headers: `Authorization` = `Bearer <gateway token>` (Dify 1.9 or newer) |
| An app → Monitoring → Tracing → **OpenTelemetry** (optional, Dify 1.20 or newer) | Endpoint: `http://undenia-gateway:8787/v1/otlp/traces`; Headers: `{"Authorization": "Bearer <token>"}`; Service name: the app's name in the evidence |

## App traces (optional, Dify 1.20 or newer)

```sh
./token.sh dify-app-support "Dify: support agent" > app-token.env
set -a; . ./app-token.env; set +a
python3 ../../configure_dify.py trace --app <app id> --service-name support-agent
```

The app's traces (its model calls and tool calls, as Dify saw them) become
`llm.request` / `llm.response` and `mcp.call` / `mcp.result` events with
`data.source = "declared"`, attributed to the token's agent and naming the app
in `declared_agent_id` (the service name). `trace` turns on Dify's
"include content" option so that the gateway can hash prompts, outputs and tool
inputs and outputs; `--no-content` keeps content in Dify (the events then carry
no content hash). Use one token per app, or one for all apps of a workspace.

## Agent identity

| Path | Attributed to (signed) | Names the app |
| --- | --- | --- |
| model calls, MCP calls (observed) | the token in the model credential and MCP headers: one per **Dify workspace** (Dify keeps both per workspace) | no |
| traces (declared) | the token in the app's trace settings: one per app or per workspace | `declared_agent_id` = the trace service name |

Run one Dify workspace per team or purpose if you need observed evidence per
team, and turn traces on to tell apps apart.

## Token rotation

Dify stores the gateway token in its model credential, MCP server headers and
trace settings. Tokens last at most `auth.max_token_ttl_secs` (30 days in the
example). Issue a new token and run `configure_dify.py model`, `mcp` and
`trace` again before it expires (a monthly cron job, for example): each
command updates what it wrote (the credential named `undenia-gateway`, the MCP
server with the same identifier, the app's trace settings) instead of adding a
second entry.

## What leaves Dify, what is recorded

- The gateway records model calls and MCP calls by hash: `store_bodies: false`
  keeps the SHA-256 of each request and response body, never the body. Prompts,
  answers, tool arguments and results, and the end-user id that Dify sends to
  the model provider (`user`) never appear in clear.
- Traces carry Dify's content to the gateway (inside your deployment), which
  hashes it on reception and drops everything outside its mapping tables
  (end-user ids, conversation ids, Dify's metadata). Set `otlp.content:
  reject` in `gateway.yaml` to refuse traces carrying content.
- Your provider key stays in the gateway (`undenia.env`); Dify only holds the
  gateway token. `configure_dify.py` never prints, logs or passes on a command
  line the token or the Dify password.

## Trust model in plain words

- **Observed** model and MCP calls are what really left Dify through the
  gateway, signed by the gateway: Dify cannot alter or omit them while it uses
  the gateway. A model or MCP server configured in Dify without the gateway is
  not recorded: run `configure_dify.py check` (it lists them), and keep the
  provider keys out of Dify.
- **Declared** trace events are what Dify says it did. The gateway signs and
  chains them, attributed to the token, and keeps the app Dify names as
  `declared_agent_id`. They add what the gateway cannot see (which app, the
  tool calls Dify runs inside its own process) but Dify could omit them.

## Failure behaviour

- The gateway is on the path of model and MCP calls: when it is down or
  refuses the token, those calls fail (fast) in Dify instead of bypassing the
  gateway. This is the strict mode, by construction. Run the gateway with
  `restart: always` (as in the example) or several replicas.
- Traces never break or slow an app: Dify exports them from its Celery worker,
  after the run. A gateway that is down gives a retryable error (Dify retries,
  then drops the unit); a refused token is dropped at once. Tested in CI: with
  the gateway stopped, an app whose model does not use the gateway still
  answers as fast.

## Limits

- **Traces name tools, not MCP servers.** Declared tool calls carry `server` =
  `<service name>:local` (Dify puts the MCP server in its own
  `dify.tool.provider_id` attribute, which the gateway does not read yet).
  Observed MCP calls carry the server.
- **Traces also declare some of Dify's own operations as tools**: the
  conversation name generation appears as a tool call `generate_name` (its
  model call is observed separately by the gateway).
- **Dify's built-in tools, plugin tools, code nodes, HTTP request nodes and
  knowledge retrieval** do not cross the gateway: only traces record them, as
  declared events.
- **One credential per workspace**: observed events cannot tell apps apart.
- **Model providers other than OpenAI-compatible routes** (Dify's Anthropic,
  Gemini... plugins) are not routed by this setup; the gateway's Anthropic
  upstream can be reached from the Anthropic plugin's API base URL setting,
  not tested here.
- **Dify 1.10 to 1.19** have no OpenTelemetry trace provider (traces off);
  MCP server headers need Dify 1.9 or newer.

## Tests

```sh
uv sync && uv run pytest                    # configure_dify.py (fake console API), checks, fixtures
cargo build -p undenia-gateway -p undenia-verify
uv run python e2e/run.py --bin-dir ../../target/debug       # Dify's plugin and trace provider code
examples/compose/ci/run.sh locked           # a real Dify with Docker (CI)
```

Fixtures (`tests/fixtures/`, content replaced by `MARK`) come from
`e2e/run.py --capture`: the model requests of Dify's OpenAI-API-compatible
plugin 0.0.93 as the provider received them through the gateway, the OTLP
requests of Dify 1.21.0's OpenTelemetry provider, and the resulting export.
