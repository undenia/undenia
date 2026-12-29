---
title: Continue
description: Record every model call and MCP tool call of Continue by sending them through undenia-gateway, with one configuration file.
---

[Continue](https://continue.dev) is a coding assistant for VS Code, JetBrains and the terminal. Send its model calls and its MCP servers through [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call becomes an `llm.request` and an `llm.response` event, each MCP tool call an `mcp.call` and an `mcp.result` event, observed, chained and signed by the gateway. Only hashes of the content are kept.

:::caution
Continue's authors no longer maintain it: its repository is read-only, and nobody fixes its security problems. This setup works with the last releases. For a new project, choose another assistant.
:::

There is nothing to install in Continue. Tested with its command line (`cn`) 1.5.40 and 1.5.47. The extensions read the same configuration file, but are not part of our tests.

## Setup

The gateway needs an upstream named `openai` that holds your provider key, and your MCP servers under `mcp.servers`. Issue one token per person or machine:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent continue-alice --name "Continue (alice)"
```

Copy [`config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/continue/config/config.yaml) to `~/.continue/config.yaml`, and set the address of your gateway and the names of your models and servers:

```yaml
models:
  - name: GPT-4.1 (recorded)
    provider: openai
    model: gpt-4.1
    apiBase: https://gateway.example.com/openai/v1
    apiKey: ${{ secrets.UNDENIA_GATEWAY_TOKEN }}
    roles: [chat, edit, apply]

mcpServers:
  - name: records
    type: streamable-http
    url: https://gateway.example.com/mcp/records
    requestOptions:
      headers:
        Authorization: Bearer ${{ secrets.UNDENIA_GATEWAY_TOKEN }}
```

Put the gateway token in the environment, or in `~/.continue/.env`:

```bash
export UNDENIA_GATEWAY_TOKEN=<gateway token>
cn
```

Give **every** model its own `apiBase`: without it, Continue calls the provider directly. For a local (stdio) MCP server, `undenia-gateway mcp-config --client continue` prints the entry to add: see [MCP clients](/en/guides/mcp-clients/).

## What is recorded

| Continue does | Undenia events |
| --- | --- |
| a model call | `llm.request` + `llm.response`: model, status, token counts, hashes of the request and of the answer |
| a call the provider refuses | the same, with its HTTP status |
| an MCP tool call | `mcp.call` + `mcp.result`: server, tool, outcome, hashes of the arguments and of the result |
| a built-in tool (files, terminal) | nothing from the gateway: the [Undenia sensor](/en/getting-started/installation/) records processes and files on the machine |

The events are attributed to the agent of the gateway token.

## Gateway outages

If the gateway is down or refuses the token, Continue shows an error: no call can happen without being recorded.

## Prevent bypass

Whoever uses Continue can change its configuration. Keep the provider keys on the gateway only and block direct access to the providers, as described in [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limits

- Continue keeps its sessions in clear in `~/.continue/sessions`. Undenia does not change that.
