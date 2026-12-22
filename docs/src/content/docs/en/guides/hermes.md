---
title: Hermes Agent
description: Record every model call and tool call of a Hermes Agent (Nous Research), with a plugin.
---

The `hermes-undenia` plugin hooks into [Hermes Agent](https://github.com/NousResearch/hermes-agent). Each model call of the agent becomes an `llm.request` and an `llm.response` event, and each tool call (built-in, plugin or MCP tool) becomes an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, answers, tool arguments and results leave Hermes.

## Install

Hermes Agent 0.16 or newer.

On Hermes 1.x (shell installer, Desktop, Docker), Hermes installs plugins itself:

```bash
hermes plugins install undenia/undenia/integrations/hermes/plugin --enable
```

If you installed Hermes with pip or uv (0.16 to 0.19), install the package in the same environment and enable the plugin:

```bash
pip install hermes-undenia
hermes plugins enable undenia
```

## Configure

Tell the plugin where to send the events, in `~/.hermes/.env`:

```bash
UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
UNDENIA_TOKEN=<gateway token>
```

Then restart Hermes (`hermes gateway restart` on Hermes 1.x).

## Which agent is recorded

The gateway or the sensor attributes each event to the Hermes process or to its gateway token. The plugin also records the agent as `declared_agent_id`: the Hermes profile name (`hermes -p coder` is recorded as `coder`), and `hermes` for the default profile. Set `UNDENIA_HERMES_AGENT_ID` to use one name for every profile.

Built-in and plugin tools are declared with `server: "hermes:local"` and their Hermes toolset. MCP tools keep their server name.

## What leaves Hermes

Only hashes of the request, the answer, the tool arguments and the tool result, plus labels: provider, model, host of the provider URL, Hermes session and turn ids, token counts, times, tool status, error class and HTTP status. Never the system prompt, the messages, chat ids, user names, keys or error messages.

A failure of Undenia never blocks or slows Hermes in the default mode. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Strict mode

With `UNDENIA_HERMES_STRICT=true`, the plugin declares each tool call before it runs. If Undenia does not accept the declaration within `UNDENIA_HERMES_STRICT_TIMEOUT` seconds (default 2), Hermes blocks the tool call and tells the model why. Hermes hooks cannot refuse a model call, so strict mode covers tools only: for model calls, use the setup below.

## Strongest setup

The plugin makes Hermes a witness. Someone who controls the Hermes host could leave calls out. Hermes works with any OpenAI-compatible endpoint, so you can also route its models through `undenia-gateway`, which records what really left for the provider, signed by construction, and refuses a call it cannot record:

```yaml
# ~/.hermes/config.yaml
model:
  provider: custom
  base_url: https://gateway.example.com/openai/v1
  default: gpt-4o
  api_key: <gateway token>
```

Keep the plugin too: it adds the tool calls and the Hermes profile, which the gateway does not see.

## Limits

- Strict mode covers tool calls. Model calls are refused only with the gateway setup.
- Auxiliary model calls (session titles, compression, vision) are recorded on Hermes 1.x, which reports them to plugins.
- A shell command run by the terminal tool is one tool call. What the command does is for the Undenia sensor to observe.
