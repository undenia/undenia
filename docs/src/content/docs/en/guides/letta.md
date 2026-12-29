---
title: Letta
description: Record every model call and MCP tool call of Letta Code agents by sending them through undenia-gateway, with two commands.
---

[Letta Code](https://docs.letta.com/letta-code/) runs agents that keep a memory across conversations. Send their model calls and MCP servers through [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call becomes an `llm.request` and an `llm.response` event, each MCP tool call an `mcp.call` and an `mcp.result` event, observed, chained and signed by the gateway. Only hashes of the content are kept.

There is nothing to install in Letta: two commands are enough. Tested with Letta Code 0.32.0 and 0.34.129, and with the latest release every week.

## Setup

The gateway needs an upstream named `openai` that holds your provider key, and your MCP servers under `mcp.servers`. Issue one token per person or machine:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent letta-alice --name "Letta (alice)"
```

Keep the agents on your machine, and connect Letta to the gateway:

```bash
export UNDENIA_GATEWAY_TOKEN=<gateway token>
letta backend local
letta connect openai-compatible \
  --base-url https://gateway.example.com/openai/v1 --api-key "$UNDENIA_GATEWAY_TOKEN"
letta --new-agent -m openai-compatible/gpt-4.1
```

Then, in `letta`, add each MCP server of the gateway to the agent:

```text
/mcp add --transport http records https://gateway.example.com/mcp/records --auth-env UNDENIA_GATEWAY_TOKEN
```

Letta keeps the key given to `letta connect` in clear in `~/.letta`, readable by you only. It is the gateway token, never a provider key: when it expires, run `letta connect` again with a new one.

## What is recorded

| Letta does | Undenia events |
| --- | --- |
| a model call | `llm.request` + `llm.response`: model, status, token counts, hashes of the request and of the answer |
| the list of models, read at start | the same, with the endpoint `/v1/models` and no model |
| a call the provider refuses | the same, with its HTTP status |
| an MCP tool call | `mcp.call` + `mcp.result`: server, tool, outcome, hashes of the arguments and of the result |
| a built-in tool (shell, files, memory) | nothing from the gateway: the [Undenia sensor](/en/getting-started/installation/) records processes and files on the machine |

The events are attributed to the agent of the gateway token.

## Gateway outages

If the gateway is down or refuses the token, the run fails: no call can happen without being recorded.

## Prevent bypass

Whoever uses Letta can connect another provider or MCP server. Keep the provider keys on the gateway only and block direct access to the providers, as described in [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limits

- Agents in Letta Cloud are not covered: Letta's servers call the models, out of reach of your gateway. Keep `letta backend local`.
- The memory and the conversations of the agents stay in clear in `~/.letta`. Undenia does not change that.
- Letta sends usage statistics to its authors. Set `LETTA_CODE_TELEM=0` to turn them off.
