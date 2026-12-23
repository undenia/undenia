---
title: Langflow
description: Record every model call, MCP tool call and built-in tool call of your Langflow flows, by pointing Langflow's provider, MCP servers and tracer at undenia-gateway.
---

[Langflow](https://www.langflow.org) builds agents and flows visually. Point three things Langflow already has at `undenia-gateway`, and every run is recorded as tamper-evident evidence:

| In Langflow | Points at | Recorded as |
| --- | --- | --- |
| The OpenAI provider (Agent, Language Model and the other components that pick a model from the provider list) | the gateway's LLM proxy | `llm.request` + `llm.response`, **observed**: signed by the gateway, which saw the call |
| MCP servers (MCP Tools component, MCP tools of agents) | the gateway's MCP proxy | `mcp.call` + `mcp.result`, **observed**, with the gateway's tool policy (allow, deny, approval) |
| The built-in Arize Phoenix tracer | the gateway's [OpenTelemetry receiver](/en/guides/otel/) | `llm.*` and `mcp.*` events, **declared**: Langflow's built-in tools (calculator, URL, API request...), custom components used as tools, and each model call as Langflow saw it |

Nothing to install on the Undenia side beyond the gateway: no package, a few environment variables and one setting per MCP server.

Tested with Langflow 1.13.3 and 1.14.1 (supported: 1.13.3 and later, below 2), headless and through the API.

## Setup

Issue a gateway token for the Langflow deployment (`undenia-gateway token --agent langflow-accounting --ttl 86400 ...`), then start Langflow with this environment (`langflow run --env-file langflow.env`, `env_file:` in Docker Compose, or a Kubernetes Secret):

```bash
# Model calls through the LLM proxy.
OPENAI_API_KEY=<gateway token>
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS=gateway.example.com

# Langflow's Phoenix tracer to the receiver.
PHOENIX_COLLECTOR_ENDPOINT=https://gateway.example.com/v1/otlp/traces#
PHOENIX_API_KEY=<gateway token>
ARIZE_PHOENIX_BATCH=true
OTEL_SERVICE_NAME=langflow-accounting
```

- `OPENAI_API_KEY` is copied by Langflow into a global variable at startup; `OPENAI_BASE_URL` sends the OpenAI provider to the gateway. Langflow refuses to send a key from its own environment to any host but `api.openai.com` unless the host is in `LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS` (write `http://host` for a host reached over plain HTTP).
- If the gateway has a private address (RFC 1918, loopback), also list it in `LANGFLOW_SSRF_ALLOWED_HOSTS`: Langflow blocks provider and MCP URLs on internal networks by default.
- The trailing `#` of `PHOENIX_COLLECTOR_ENDPOINT` matters: the tracer appends `/v1/traces` to the endpoint, which the `#` turns into a URL fragment that is never sent, so the spans reach `/v1/otlp/traces`.
- `ARIZE_PHOENIX_BATCH=true` is required. Without it, the tracer sends every span in the flow's path, one request each: a slow gateway then slows every run, and a busy Langflow reaches the gateway's per-token rate limit.
- `OTEL_SERVICE_NAME` names the deployment in the events (`via`, `server = <name>:local`).

Then register each MCP server with the gateway's URL, once, in **Settings → MCP Servers**: URL `https://gateway.example.com/mcp/<name>`, header `Authorization: Bearer <gateway token>`. The server must be declared in the gateway's `mcp.servers`. The same with a script, through Langflow's API:

```bash
export LANGFLOW_API_KEY=...      # Settings → Langflow API Keys
export UNDENIA_TOKEN=...         # the gateway token
python configure.py --langflow http://127.0.0.1:7860 --gateway https://gateway.example.com --mcp github
```

[`configure.py`](https://github.com/undenia/undenia/blob/main/integrations/langflow/examples/configure.py) (standard library only) can also store the gateway as the OpenAI provider with `--openai`, instead of the environment. Langflow checks a new provider key with one small model call (prompt `test`) to the provider's base URL: the script stores the base URL first, and that call is recorded by the gateway like any other. The example environment is [`langflow.env`](https://github.com/undenia/undenia/blob/main/integrations/langflow/examples/langflow.env).

Flows need no change. Components that pick a model from Langflow's provider list use the gateway as soon as the provider points at it; the OpenAI component has its own "OpenAI API Base" field for the same purpose.

## What is recorded

| Source | Undenia events | Notes |
| --- | --- | --- |
| model call, through the LLM proxy | `llm.request` + `llm.response` | observed: model, status, tokens, `body_sha256` of the bytes sent and received, streamed calls included; a failed call keeps the provider's status (400, 429...) |
| MCP tool call, through the MCP proxy | `mcp.call` + `mcp.result` | observed: server, tool, `args_sha256`, `result_sha256`, `status` (`ok`, `tool_error`, `blocked`...) and the policy decision |
| model call span (`ChatOpenAI`, `Language Model`) | `llm.request` + `llm.response` | declared: `provider`, `model`, `tokens_in`, `tokens_out`, `finish_reasons`, hashes of the messages and of the answer |
| tool call span (built-in tools, custom components, MCP tools) | `mcp.call` + `mcp.result` | declared: `tool`, `server` = `<OTEL_SERVICE_NAME>:local`, `call_id` (the span id), `args_sha256`, `result_sha256` |
| failed model or tool call | `error` | the exception type (`ValueError`...) and `error_message_sha256`; the message itself is not recorded |
| component runs, the run span | none | context |

Every event is attributed to the gateway token's agent. MCP tool calls appear twice, observed by the proxy and declared by the tracer, which lets you compare what Langflow reported with what really happened.

## Content capture

The proxies hash what passes through them, and store bodies only as the gateway's `recording` settings say (encrypted, redacted). The tracer puts prompts, answers, tool arguments and results on its spans, in clear, over TLS to the gateway, which keeps only SHA-256 hashes and drops the rest at reception. Langflow masks fields named like `api_key` or `password` in component inputs before they reach the tracer. If content must never reach the gateway's receiver, set `otlp.content: reject` on the gateway: the tracer's spans are then refused, and the proxies' observed events remain.

## Agent identity

The gateway token is the identity: one token per Langflow deployment, or per team. The flow's name is only on the run span, which the receiver does not read, so declared events carry the service name as `declared_agent_id`. For one identity per flow, give each team or flow its own Langflow user, with its own gateway token in its global variables and MCP server settings.

## Failure behaviour

- **Proxies**: the gateway is in the call path. If it is down, model and MCP calls fail, as they would if the provider were down; if an event cannot be recorded, the call is refused (fail closed).
- **Tracer**: with `ARIZE_PHOENIX_BATCH=true`, spans leave from a background thread. A gateway that is slow, refuses the token (401), limits (429), fails (500, 503) or is unreachable never breaks or slows a run; the tests time this against a real Langflow. Spans still queued when Langflow stops (up to 5 seconds of them) are lost.

## Limits

- Each run of a Language Model component also appears as a declared model call with `model = unknown` (Langflow's own span for the component, next to the model call itself). Recognisable and harmless; a receiver fix is planned.
- Declared events are named after `OTEL_SERVICE_NAME`, not after the flow.
- The tracer part needs Langflow 1.13.3 or later: older releases mix up the spans of flows running at the same time. The proxies work with any release.
- Langflow's own OpenTelemetry export (`OTEL_EXPORTER_OTLP_*`) carries application telemetry only (requests, run times), never prompts or tool calls: it is not a substitute for the tracer.
- Traceloop's tracer, also built into Langflow, reaches the receiver too, but Langflow sends its spans without batching, in the flow's path: use the Phoenix tracer.
