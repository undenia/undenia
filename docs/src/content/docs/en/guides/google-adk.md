---
title: Google ADK
description: Record every model call and tool call of agents built with Google's Agent Development Kit (ADK), with one plugin on the app.
---

The Google ADK connector is a plugin for Google's [Agent Development Kit](https://github.com/google/adk-python) (`google-adk-undenia`). Registered once on your app, it sees every model call and every tool call of every agent, sub-agent and tool. Each model call becomes an `llm.request` and an `llm.response` event, and each tool call an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, answers, tool arguments and results leave your application.

## Install

```bash
pip install google-adk-undenia      # Python 3.10+, google-adk 1.9+ (1.x and 2.x)
```

## Configure

Add the plugin to your app, first in the list:

```python
from google.adk.apps import App
from google_adk_undenia import UndeniaPlugin

app = App(name="support", root_agent=root_agent, plugins=[UndeniaPlugin()])
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
```

On ADK releases before 1.14, pass it to the runner instead: `Runner(..., plugins=[UndeniaPlugin()])`. With `adk web` or `adk api_server`, no code is needed:

```bash
adk web --extra_plugins google_adk_undenia.UndeniaPlugin
```

Put the plugin first: ADK stops at the first plugin that answers a callback, and this one never answers (except to refuse a call in strict mode), so the plugins after it still see every call.

## What is recorded

| In ADK | In Undenia |
| --- | --- |
| A model call (Gemini, Vertex AI, LiteLLM and Claude models) | `llm.request` + `llm.response`: provider, model, token counts, finish reason, hashes of the request and of the final answer. A streamed answer is recorded once, with its number of chunks |
| A failed model call | `llm.response` with `error`: the exception class, its code and its API status (`INVALID_ARGUMENT`…), never the message |
| A function tool, an agent used as a tool, an OpenAPI tool | `mcp.call` + `mcp.result` on the server `google-adk:local`, with the ADK tool class, hashes of the arguments and of the result |
| An MCP tool | the same, on the server `mcp:<host>` or `mcp:stdio:<command>` |
| A failed or cancelled tool call | `mcp.result` with `status` `error` or `cancelled` and the exception class |

Each event also carries the ADK app name, the agent name, the invocation id, and the SHA-256 of the session id and of the user id. The ids themselves never leave: applications often use an e-mail address or a phone number there.

## Which agent is recorded

The gateway or the sensor attributes each event to your application's process or to its gateway token. The connector records the ADK agent behind the call as `declared_agent_id`, as `<app name>/<agent name>` (for example `support/root_agent`). Change the pattern with `UNDENIA_GOOGLE_ADK_AGENT_FORMAT` (placeholders `{app}` and `{agent}`), or fix one id with `UNDENIA_GOOGLE_ADK_AGENT_ID`.

## Failures of Undenia

A failure of Undenia never blocks or slows your agents. Events go into a bounded queue and are sent in the background; the plugin never changes a request, an answer or a tool result. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Strict mode

When a call must not happen without evidence, turn strict mode on:

```bash
export UNDENIA_GOOGLE_ADK_STRICT=all        # or tools, or models
export UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT=2  # seconds
```

Each tool call (`tools`) or model call (`models`) is then declared before it runs. If Undenia does not accept the declaration in time, the call does not happen: the model gets an error as the tool's result, or the agent's turn ends with the error code `UNDENIA_NOT_RECORDED` and nothing reaches the provider. The default mode never blocks.

## Strongest setup

The connector makes your application a witness. Someone who controls it could leave calls out. For model calls recorded independently of the application, route LiteLLM models (`LiteLlm(model="openai/...")`, `"anthropic/..."`) through `undenia-gateway`: it records each call it forwards, signed with its own key, and the connector adds which agent and tools were involved. The repository's end-to-end test runs ADK with the plugin against the gateway and checks the export with both verifiers.

## Limits

- `undenia-gateway` does not proxy the Gemini API yet: Gemini calls are recorded by the plugin only.
- Tools that Gemini runs on Google's side (Google Search grounding, code execution) never reach the plugin: they are covered by the hash of the model's answer only.
- Live sessions (`run_live`, bidirectional streaming) are recorded but not covered by the tests yet.
- A plugin placed before this one that answers a callback (a cache, a guard) hides that call from it.
