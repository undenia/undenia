---
title: AutoGPT
description: Record every model call and MCP tool call of your AutoGPT agents and chat by sending them through undenia-gateway.
---

[AutoGPT](https://github.com/Significant-Gravitas/AutoGPT) is a platform to build and run agents made of blocks, which you can host yourself. Send its model calls and its MCP servers through [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call becomes an `llm.request` and an `llm.response` event, each MCP tool call an `mcp.call` and an `mcp.result` event, observed, chained and signed by the gateway. Only hashes of the content are kept.

There is nothing to install in AutoGPT. Tested with the official all-in-one image `significantgravitas/autogpt` 0.12.2 and 0.12.27, and with the latest release every week.

## Environment

The gateway needs your providers as upstreams (`openai`, `anthropic`) and your MCP servers under `mcp.servers`. Issue one token for the AutoGPT installation:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent autogpt-prod --name "AutoGPT"
```

Add these variables to AutoGPT ([`autogpt.env`](https://github.com/undenia/undenia/blob/main/integrations/autogpt/config/autogpt.env)) and restart it:

```bash
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
ANTHROPIC_BASE_URL=https://gateway.example.com/anthropic
CHAT_USE_LOCAL=true
CHAT_BASE_URL=https://gateway.example.com/openai/v1
CHAT_API_KEY=<gateway token>
CHAT_FAST_STANDARD_MODEL=gpt-5-mini
GRAPHITI_LLM_MODEL=gpt-5-mini
GRAPHITI_RERANKER_MODEL=gpt-5-mini
GRAPHITI_EMBEDDER_MODEL=text-embedding-3-large
```

The first two are for the AI blocks. The others are for the chat, its memory and the summary that AutoGPT writes after each run. You can replace `gpt-5-mini` with another model of the upstream.

## AI blocks

1. In the integrations settings, add an OpenAI or Anthropic API key whose value is the **gateway token**. Your provider keys stay on the gateway.
2. Use this key in the AI blocks of your agents, with an OpenAI or Anthropic model.

## MCP Tool block

1. In an **MCP Tool** block, enter the address of your server on the gateway, such as `https://gateway.example.com/mcp/records`.
2. When the block asks for a token, enter the **gateway token**, then select a tool.

AutoGPT only sends the token over HTTPS. It also refuses private addresses. If your gateway has one, add it to the environment:

```bash
TRUST_ENDPOINTS_FOR_REQUESTS=["https://gateway.example.com"]
```

## What is recorded

| AutoGPT does | Undenia events |
| --- | --- |
| a model call, by a block, the chat, its memory or a run summary | `llm.request` + `llm.response`: model, status, token counts, hashes of the request and of the answer |
| a call the provider refuses | the same, with its HTTP status, each time AutoGPT tries again |
| an MCP tool call | `mcp.call` + `mcp.result`: server, tool, outcome, hashes of the arguments and of the result |

The events are attributed to the agent of the gateway token. To tell two agents apart, give each one its own API key, with its own token.

## Gateway outages

If the gateway is down or refuses the token, the block gives no answer: no call can happen without being recorded.

## Limits

- Only blocks with an OpenAI or Anthropic model go through the gateway this way. AutoGPT calls OpenRouter and other providers at fixed addresses: do not store keys for them.
- `CHAT_USE_LOCAL` turns off the extended thinking of the chat, which needs the Claude Agent SDK.
- AutoGPT indexes its blocks when it starts, which takes more than 1,000 embedding calls the first time. They are recorded too. If the gateway answers 429, raise `limits.requests_per_minute` and `limits.burst` in its configuration.
- Blocks that call other services, such as web search or HTTP requests, do not go through the gateway and are not recorded.
- Whoever edits the agents can use another key. Keep the provider keys on the gateway only and block direct access to the providers, as described in [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- AutoGPT keeps the inputs and outputs of runs in clear in its own database. Undenia does not change that.
