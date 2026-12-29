---
title: n8n
description: Record the model calls, tool calls and approvals of your n8n AI workflows.
---

[n8n](https://n8n.io) is an automation tool; its **AI Agent** node is how many teams build agents. Undenia records what those workflows do in four ways, which you can combine:

1. **Model calls through `undenia-gateway`**: the OpenAI credential points at the gateway, which records every model call it forwards, signed with its own key.
2. **MCP tools through the gateway**: the MCP Client Tool node points at the gateway, which records every tool call and applies its policy.
3. **n8n's traces** (self-hosted n8n 2.46 or later): n8n sends its OpenTelemetry traces to the gateway, which records the agents' other tools (Code tool, HTTP Request tool, sub-workflows).
4. **The Undenia node** (`n8n-nodes-undenia`): declares tool calls and approvals made outside the AI nodes.

Only SHA-256 hashes of content leave n8n. n8n is fair-code (Sustainable Use License), not open source; the Undenia node is Apache-2.0 and contains no n8n code. Tested with n8n 1.123 and 2.50.

## Model calls through the gateway

Make a gateway token for the n8n instance (`undenia-gateway token --agent n8n-prod --name "n8n production" --ttl 2592000`), then in n8n create an **OpenAI** credential:

| Field | Value |
| --- | --- |
| API Key | the gateway token |
| Base URL | `http://<gateway>:8787/openai/v1` |

Use it in the **OpenAI Chat Model** of your AI Agents. Both modes of the node work ("Use Responses API" on or off), and so do streamed answers (AI Agent *Options → Enable Streaming* with a trigger that streams). The provider key stays in the gateway. Keep the URL in the credential rather than in the node's *Options → Base URL*: n8n checks that option against the credential.

n8n's Anthropic and Gemini credentials have no Base URL: send those models through an OpenAI-compatible upstream of the gateway, or record them through n8n's traces (below).

## MCP tools through the gateway

Declare the MCP server in the gateway configuration (`mcp.servers`, see [MCP clients](/en/guides/mcp-clients/)), then in the **MCP Client Tool** node:

| Field | Value |
| --- | --- |
| Endpoint | `http://<gateway>:8787/mcp/<server>` |
| Server Transport | HTTP Streamable |
| Authentication | Bearer Auth, with a Bearer credential holding the gateway token |

Add the gateway's host name to `mcp.allowed_hosts`. The gateway records the MCP tool name (`search_notes`), while n8n shows the model a name prefixed with the node's name (`notes_search_notes`).

## n8n's traces

Self-hosted n8n 2.46 or later sends OpenTelemetry traces with AI attributes. Point them at the gateway's [OTLP receiver](/en/guides/otel/):

```bash
N8N_OTEL_ENABLED=true
N8N_OTEL_EXPORTER_OTLP_ENDPOINT=http://<gateway>:8787
N8N_OTEL_EXPORTER_OTLP_TRACING_PATH=/v1/otlp/traces
N8N_OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <gateway token>"
N8N_OTEL_EXPORTER_SERVICE_NAME=n8n-prod   # recorded as the claimed agent
```

Each model call of an agent becomes `llm.request` + `llm.response`, and each tool call (any tool) `mcp.call` + `mcp.result` with `server: "n8n:local"` and, when it fails, `error` (the error class). n8n's traces carry no content, so these events have names, times, token counts and errors, not hashes. Executions started by hand in the editor are not traced (`N8N_OTEL_TRACES_PRODUCTION_ONLY`).

## The Undenia node

Install it from **Settings → Community nodes → Install**, package `n8n-nodes-undenia` (self-hosted n8n), or with `npm install n8n-nodes-undenia` in `~/.n8n/nodes` and a restart. Create an **Undenia Gateway API** credential with the gateway URL and a gateway token; its test checks the token.

| Operation | Events | Fields |
| --- | --- | --- |
| Tool Call → Declare | `mcp.call` and/or `mcp.result` | *Tool*, *Server* (default `n8n:local`), *Arguments* and *Result* (hashed), *Call ID*, *Failed* and *Error Code* |
| Approval → Request | `approval.requested` | *Action*, *Request ID* (default: the execution id), *Approver Identity* (hashed), *Approver Role* |
| Approval → Decide | `approval.decided` | the same, and *Decision*: approved, rejected or expired |

Place it after the step it describes: after an HTTP Request node that pays (*Tool Call → Declare*, *Arguments* = `{{ $('HTTP Request').params }}`, *Result* = `{{ $json }}`), or around a Wait node that sends an approval request (*Approval → Request* before, *Approval → Decide* after, same *Request ID*). Items pass through unchanged.

The [template workflow](https://github.com/undenia/undenia/blob/main/integrations/n8n/examples/workflow-template.json) (a refund assistant) and a [Docker Compose example](https://github.com/undenia/undenia/tree/main/integrations/n8n/examples/compose) put all four parts together.

## What is recorded

| n8n | Undenia | |
| --- | --- | --- |
| Model call (OpenAI credential through the gateway) | `llm.request` + `llm.response` | observed: model, stream, status, tokens, hashes of the HTTP bodies |
| MCP Client Tool call through the gateway | `mcp.call` + `mcp.result` | observed: server, tool, status (`ok`, `tool_error`), hashes of arguments and result |
| Agent model and tool calls in n8n's traces | `llm.*`, `mcp.*` | declared: model, tokens, tool, `server: "n8n:local"`, error class, no content |
| Undenia node | `mcp.*`, `approval.*` | declared: the fields above, `workflow_id`, `execution_id`, node name |

## Which agent is recorded

The gateway attributes every event to the agent of its token. The Undenia node also records the workflow as the claimed agent (`declared_agent_id` = `n8n-workflow-<workflow id>`, *Options → Agent ID* to change it); events from n8n's traces claim the service name. Give each n8n instance, or each team, its own token.

## Failures

By default the Undenia node sends its events in the background and returns at once: a gateway that is down or stuck never fails or slows the workflow. Failures are counted and logged with a short reason (HTTP status, error code), never content.

With **Options → Strict**, the node waits (at most *Timeout*, 2 seconds by default) and fails when the gateway did not record the events, so the workflow does not go on without its evidence. Use n8n's **On Error** setting on the node to stop the workflow, continue, or route the failure to the error output.

Model calls and MCP calls through the gateway fail when the gateway is down, like any unreachable provider: nothing goes around Undenia. n8n drops traces it cannot send; executions go on.

## What leaves n8n

From the Undenia node: the tool, server, action, role, decision and error code you typed, the workflow id, execution id and node name, and SHA-256 hashes of the arguments, the result and the approver identity (trimmed and lower-cased). Never an argument, a result or an e-mail address. Do not type names, e-mail addresses or error messages in the fields sent in clear. The token travels only in the `Authorization` header.

From n8n's traces: workflow, node and model names, ids, times, token counts and error classes. Through the gateway: the HTTP requests themselves, which the gateway reduces to hashes (and stores encrypted only if you enable `store_bodies`).

## Network

- The gateway usually sits on the same private network as n8n (a Docker network) and listens on plain HTTP; use `https://` with a certificate n8n trusts (`NODE_EXTRA_CA_CERTS`) when it crosses a network you do not control. *Ignore SSL Issues* exists but weakens the connection.
- With n8n's SSRF protection on (`N8N_SSRF_PROTECTION_ENABLED=true`), private addresses are blocked: allow the gateway with `N8N_SSRF_ALLOWED_HOSTNAMES=<gateway host>` or `N8N_SSRF_ALLOWED_IP_RANGES=<its address>/32`.

## Strongest setup

The Undenia node and n8n's traces make n8n a witness: someone who can edit a workflow can remove a node or change a credential. The gateway route is the evidence: keep the provider keys and the MCP servers' credentials only in the gateway, and allow only the gateway host to reach the providers, so that bypassing Undenia breaks the AI nodes instead of going unnoticed. Run the local sensor on the n8n host as well.

## Limits

- n8n Cloud cannot reach a gateway on your network, set environment variables (traces) or install unverified community nodes. The Undenia node is not verified by n8n: n8n's package scanner requires the MIT license, and the node is Apache-2.0.
- Tools of an AI Agent that are not MCP tools are recorded only through n8n's traces (n8n 2.46 or later), without hashes of their arguments and results.
- The hashes the gateway records are hashes of the HTTP bodies; the Undenia node hashes what you give it. Hashes of short or guessable content (a yes/no answer, a small number) can be found by trying values.
