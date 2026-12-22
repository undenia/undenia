---
title: OpenClaw
description: Record every model call and tool call of your OpenClaw agents, with an option to block tool calls that cannot be recorded.
---

The `@undenia/openclaw` plugin hooks into [OpenClaw](https://github.com/openclaw/openclaw)'s plugin system. Each model attempt becomes an `llm.request` and an `llm.response` event, and each tool call (shell, files, MCP servers, plugin tools) becomes an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, answers, tool arguments and results leave OpenClaw.

## Install

```bash
openclaw plugins install @undenia/openclaw
openclaw plugins enable undenia
```

OpenClaw 2026.11.1 or newer, Node.js 24.16 or newer. During install, OpenClaw asks you to approve read access to conversations: the model hooks need it, and the plugin only hashes what it reads.

## Configure

```json
{
  "plugins": {
    "entries": {
      "undenia": {
        "enabled": true,
        "config": { "endpoint": "https://gateway.example.com" }
      }
    }
  }
}
```

```bash
export UNDENIA_TOKEN=<gateway token>   # in the environment of the OpenClaw Gateway
```

With the local sensor, no setting is needed: the plugin uses the sensor's socket by default. If you load the plugin from a folder (`plugins.load.paths`) instead of installing it, add `"hooks": { "allowConversationAccess": true }` to the entry; without it, tool calls are recorded but model calls are not.

| Setting | Default |
| --- | --- |
| `endpoint` (`unix://`, `pipe://` or `https://`) | `UNDENIA_ENDPOINT`, else the local sensor |
| `token` | `UNDENIA_TOKEN` |
| `strict` | `false` (`UNDENIA_OPENCLAW_STRICT`) |
| `strictTimeoutMs` | `2000` |
| `agentId` | the OpenClaw agent id, else the session id |
| `recordModelCalls`, `recordToolCalls` | `true` |

## Which agent is recorded

The gateway or the sensor attributes each event to the OpenClaw process or to its gateway token. The plugin also records the OpenClaw agent that acted (`main` by default) as `declared_agent_id`. Set `agentId` to declare a fixed name instead.

## What leaves OpenClaw

Hashes of the system prompt, prompt and history of each model attempt, of the answer, of tool arguments, results and error messages. In clear: provider, model, token counts, stop reason, tool name, MCP server name (`openclaw:local` for built-in tools), OpenClaw's run, session and tool call ids, durations, and the error type and code of a failure. Never the session key, the sender, the channel or a workspace path.

## Strict mode

With `"strict": true`, the plugin declares each tool call before it runs and waits until the sensor or the gateway accepts the declaration. If that fails or takes longer than `strictTimeoutMs`, OpenClaw blocks the tool call and tells the model why. The plugin runs after the other plugins' tool policies, so it is the last gate before the call. In the default mode, a failure of Undenia never blocks or slows OpenClaw: events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

Strict mode covers tool calls. Model calls are recorded but never blocked by the plugin: to refuse model calls that cannot be recorded, route them through `undenia-gateway`.

## Strongest setup

The plugin makes OpenClaw a witness. Someone who controls the OpenClaw host could leave calls out. To also record what really left for the model provider, signed by construction, point OpenClaw's model provider at `undenia-gateway` (gateway URL as `baseUrl`, gateway token as API key). The [Docker Compose example](https://github.com/undenia/undenia/tree/main/integrations/openclaw/examples/compose) does exactly that.

## Limits

- One event pair per model attempt, not per HTTP request: an attempt that calls tools makes several provider requests (`provider_calls`).
- OpenClaw emits these hooks for the runtimes it owns (the embedded runtime, `openclaw agent exec`, the CLI backends such as `claude-cli`). Where a runtime does not emit them, nothing is recorded: older OpenClaw versions did not run plugin hooks for the delegated Claude CLI runtime, nested descendants of a CLI backend do not report their tool results, and incognito sessions have no model hooks. Put `undenia-gateway` on the model path to cover these cases.
- An `mcp.call` without `mcp.result` means the call was declared but did not run or was not reported (blocked later, approval denied, stopped).
