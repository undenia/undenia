---
title: Dify
description: Record every model call and every MCP tool call of your Dify apps by routing Dify's model provider and MCP servers through undenia-gateway, with optional app traces.
---

[Dify](https://github.com/langgenius/dify) calls OpenAI-compatible model endpoints and MCP servers. Point both at [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call of your agents, chatflows and workflows becomes an `llm.request` and an `llm.response` event, and each MCP tool call an `mcp.call` and an `mcp.result` event, observed and signed by the gateway. Optionally, Dify's own OpenTelemetry trace provider sends each app's traces to the gateway too, as declared events that name the app. Nothing is installed in Dify, and only hashes of prompts, answers, tool arguments and results are chained.

Tested with Dify 1.10.0 (lowest supported), 1.21.0 and the latest release every week. App traces need Dify 1.20.0 or newer.

## Install

The setup lives in [`integrations/dify`](https://github.com/undenia/undenia/tree/main/integrations/dify). With Dify's own Docker Compose deployment, generate the gateway keys and a token for the Dify workspace (only the gateway sees your provider key):

```bash
cd integrations/dify/examples/compose
export OPENAI_API_KEY=...
./setup.sh            # writes undenia.env and dify-token.env: never commit them
```

List your MCP servers under `mcp.servers` in `gateway.yaml`. Then add the gateway to Dify's deployment, in Dify's `docker/.env`:

```bash
UNDENIA_DIR=/path/to/undenia/integrations/dify/examples/compose
COMPOSE_FILE=docker-compose.yaml:/path/to/undenia/integrations/dify/examples/compose/docker-compose.undenia.yaml
```

and start Dify as usual with `docker compose up -d`. The override adds the `undenia-gateway` service on Dify's network and lets Dify's SSRF proxy reach it.

Finally, point the workspace at the gateway with `configure_dify.py` (Python standard library only):

```bash
set -a; . ./dify-token.env; set +a          # UNDENIA_TOKEN
export DIFY_URL=http://localhost DIFY_EMAIL=admin@example.com
read -rs DIFY_PASSWORD && export DIFY_PASSWORD
python3 ../../configure_dify.py model --model gpt-4o-mini --set-default
python3 ../../configure_dify.py mcp --server notes
python3 ../../configure_dify.py check
```

`model` installs the OpenAI-API-compatible model provider from the Dify Marketplace if it is missing and adds the model with the gateway as its endpoint and the gateway token as its API key. `mcp` adds an MCP server through the gateway's `/mcp/<name>` proxy with the token in its headers. `check` exits with status 1 and lists the models and MCP servers that call something else than the gateway. Running a command again updates what it wrote, which is also how you rotate the token (tokens last at most 30 days).

## Configuration by hand

| Dify setting | Value |
| --- | --- |
| Settings → Model Provider → OpenAI-API-compatible → Add Model | API Key: the gateway token; API endpoint URL: `http://undenia-gateway:8787/openai/v1`; Function calling: Tool Call; Stream function calling: Support |
| Tools → MCP → Add MCP Server (HTTP) | Server URL: `http://undenia-gateway:8787/mcp/<name>`; Headers: `Authorization` = `Bearer <gateway token>` |
| An app → Monitoring → Tracing → OpenTelemetry (optional) | Endpoint: `http://undenia-gateway:8787/v1/otlp/traces`; Headers: `{"Authorization": "Bearer <token>"}`; Service name: the app's name in the evidence |

Outside Docker Compose, run the gateway where Dify's API, worker and plugin daemon reach it, use its address instead of `http://undenia-gateway:8787`, and allow its host in Dify's SSRF proxy (`SSRF_PROXY_ALLOW_PRIVATE_DOMAINS`, Dify 1.15 or newer).

## App traces

```bash
./token.sh dify-app-support "Dify: support agent" > app-token.env
set -a; . ./app-token.env; set +a
python3 ../../configure_dify.py trace --app <app id> --service-name support-agent
```

The app's model calls and tool calls, as Dify saw them, become `llm.*` and `mcp.*` events with `data.source = "declared"`, attributed to the token and naming the app in `declared_agent_id`. They also cover what never crosses the gateway: Dify's built-in and plugin tools. `trace` turns on Dify's content option so that the gateway can hash prompts and outputs; `--no-content` keeps content in Dify.

## What is recorded

| Dify does | Event |
| --- | --- |
| a model call, streamed or not | `llm.request`, `llm.response` (`body_sha256`, `status`, tokens), observed |
| a model call rejected by the provider | `llm.response` with its HTTP status |
| an MCP tool call | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`), observed |
| a tool call denied by the gateway policy | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| with traces: an LLM span | `llm.request`, `llm.response`, declared, `declared_agent_id` = the app |
| with traces: a tool span (MCP, built-in, plugin, tool node) | `mcp.call`, `mcp.result` (`server: <app>:local`), declared |

Observed events are attributed to the workspace token: Dify keeps model credentials and MCP servers per workspace. Traces tell apps apart.

## Trust model, in plain words

Model and MCP calls are recorded because they go through the gateway, which signs what it saw: Dify cannot alter or omit them while it uses the gateway. Traces are what Dify says it did: the gateway signs and chains them under the app's token, but Dify could leave some out. If the gateway is down, model and MCP calls fail in Dify instead of happening unrecorded; traces are sent after each run, from Dify's worker, and never slow or break an app.

## Prevent bypass

A Dify administrator can add a model provider or an MCP server that does not use the gateway. `configure_dify.py check` lists them, including providers that use Dify's hosted credentials. Keep provider keys out of Dify and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) section.

## Limits

- Observed events cannot tell apps of the same workspace apart; turn traces on, or use one workspace per team.
- Declared tool calls name the tool but not its MCP server.
- Dify's built-in tools, plugin tools, code and HTTP request nodes and knowledge retrieval do not cross the gateway: only traces record them.
- Dify 1.10 to 1.19 have no OpenTelemetry trace provider.
- Dify keeps prompts and answers in clear in its own logs and database.
