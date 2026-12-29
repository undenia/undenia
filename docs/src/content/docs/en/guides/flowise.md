---
title: Flowise
description: Record every model call and MCP tool call of your Flowise chatflows and agentflows by sending them through undenia-gateway.
---

[Flowise](https://github.com/FlowiseAI/Flowise) is a visual builder of agents that you host yourself. Send its model calls and its MCP servers through [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call becomes an `llm.request` and an `llm.response` event, each MCP tool call an `mcp.call` and an `mcp.result` event, observed, chained and signed by the gateway. Only hashes of the content are kept.

There is nothing to install in Flowise. Tested with the official image 3.1.0 and 3.1.4, and with the latest release every week.

:::note
The official image 3.1.4 stops at startup with its default SQLite database (`this.db.exec is not a function`). Our tests use PostgreSQL (`DATABASE_TYPE=postgres`), which works.
:::

## Environment

The gateway needs your providers as upstreams (`openai`, `anthropic`) and your MCP servers under `mcp.servers`. Issue one token for the Flowise installation:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent flowise-prod --name "Flowise"
```

Add these variables to Flowise ([`flowise.env`](https://github.com/undenia/undenia/blob/main/integrations/flowise/config/flowise.env)) and restart it:

```bash
UNDENIA_GATEWAY_TOKEN=<gateway token>
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
ANTHROPIC_BASE_URL=https://gateway.example.com/anthropic
```

OpenAI and Anthropic models then go through the gateway, in every flow.

## Models

1. In **Credentials**, create an OpenAI or Anthropic credential whose key is the **gateway token**. Your provider keys stay on the gateway.
2. Use this credential in the model node of your flows.
3. If an OpenAI node has a **Base Path**, set it to `https://gateway.example.com/openai/v1`: it wins over the variable. For another OpenAI-compatible provider, use the address of its upstream.

## MCP tools

1. In **Variables**, create `UNDENIA_GATEWAY_TOKEN` with the type **Runtime**: Flowise reads it from its environment.
2. In a **Custom MCP** node, use this configuration ([`mcp.json`](https://github.com/undenia/undenia/blob/main/integrations/flowise/config/mcp.json)), with the name of your server:

```json
{
  "url": "https://gateway.example.com/mcp/records",
  "headers": { "Authorization": "Bearer {{$vars.UNDENIA_GATEWAY_TOKEN}}" }
}
```

3. Refresh the available actions and select your tools.

Flowise refuses MCP servers on private addresses. If your gateway has one, turn this check off and list the ranges that must stay refused. For a gateway in `10.0.0.0/8`:

```bash
HTTP_SECURITY_CHECK=false
HTTP_DENY_LIST=127.0.0.0/8,169.254.0.0/16,172.16.0.0/12,192.168.0.0/16,::1,fc00::/7,fe80::/10,localhost
```

## What is recorded

| Flowise does | Undenia events |
| --- | --- |
| a model call | `llm.request` + `llm.response`: model, status, token counts, hashes of the request and of the answer |
| a call the provider refuses | the same, with its HTTP status, each time Flowise tries again |
| an MCP tool call | `mcp.call` + `mcp.result`: server, tool, outcome, hashes of the arguments and of the result |

The events are attributed to the agent of the gateway token. To tell two flows apart, give each one its own credential, with its own token.

## Gateway outages

If the gateway is down or refuses the token, the flow gives no answer: no call can happen without being recorded.

## Limits

- Flowise connects to the MCP server again for each tool call, which takes several requests. If the gateway answers 429, raise `limits.requests_per_minute` and `limits.burst` in its configuration.
- Flowise's own tools, such as its calculator, custom functions and HTTP node, do not go through the gateway and are not recorded.
- Whoever edits the flows can use another credential or address. Keep the provider keys on the gateway only and block direct access to the providers, as described in [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Flowise keeps conversations in clear in its own database. Undenia does not change that.
