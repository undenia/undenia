---
title: OpenCode
description: Record every tool call of the OpenCode coding agent, and its model calls through undenia-gateway.
---

The `opencode-undenia` plugin hooks into [OpenCode](https://github.com/anomalyco/opencode). Each tool call (shell command, file read or edit, MCP tool, subagent) becomes an `mcp.call` event before it runs and an `mcp.result` event after. Each permission prompt becomes an `approval.requested` and an `approval.decided` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of tool arguments and outputs leave OpenCode.

## Install

```jsonc
// opencode.json
{
  "$schema": "https://opencode.ai/config.json",
  "plugin": ["opencode-undenia"]
}
```

OpenCode installs the plugin from npm when it starts. OpenCode 1.15 or newer.

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock (default)
export UNDENIA_TOKEN=<gateway token>
opencode
```

The token is read from the environment only: the plugin refuses it in `opencode.json`, a file that is often committed.

## Model calls

The plugin sees tool calls, not what OpenCode sends to the model provider. To record model calls too, point OpenCode's provider at `undenia-gateway`, with the gateway token as API key. The gateway records every call, signed with its own key, and the provider key never reaches the laptop.

```json
{
  "provider": {
    "openai": {
      "options": {
        "baseURL": "https://gateway.example.com/openai/v1",
        "apiKey": "{env:UNDENIA_TOKEN}"
      }
    }
  },
  "plugin": ["opencode-undenia"]
}
```

## Which agent is recorded

The gateway or the sensor attributes each event to the OpenCode process or to its gateway token. The plugin also records the OpenCode agent behind the call (`build`, `plan`, or a subagent such as `general`) as `declared_agent_id` (`opencode/build`), with the session id, and the parent session for subagents. Set `agentId` (or `UNDENIA_OPENCODE_AGENT`) to change the `opencode` prefix.

## Strict mode

With `"strict": true` (or `UNDENIA_OPENCODE_STRICT=true`), the plugin sends each `mcp.call` before the tool runs and waits for Undenia to accept it. If Undenia does not accept it within `strictTimeout` seconds (default 2), OpenCode reports the tool call as failed and the tool does not run. In the default mode, a failure of Undenia never blocks or slows OpenCode. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

```json
{ "plugin": [["opencode-undenia", { "strict": true, "strictTimeout": 2 }]] }
```

## What leaves OpenCode

The tool name, the MCP server name, the call id, the session id, the agent name, the shell exit code, and SHA-256 hashes of the arguments and of the output. Never the command, the file contents, the output, an error message, a prompt or an answer.

## Strongest setup

The plugin makes OpenCode a witness: someone who controls the machine could disable it. To also record what really left for the model provider, signed by construction, route OpenCode's provider through `undenia-gateway` as shown above, and run the local sensor, which observes processes and files on its own.

## Limits

- Model calls are recorded only through the gateway. The plugin does not declare `llm.*` events: OpenCode's hooks do not expose the request and the response.
- Strict mode blocks tool calls, not model calls.
- In `opencode run` (non-interactive), OpenCode rejects permission prompts by itself. The decision is recorded with the configured `approver` (default `local-user`).
