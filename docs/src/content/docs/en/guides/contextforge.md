---
title: ContextForge
description: Record every tool call that goes through the ContextForge MCP gateway, with one plugin in its configuration.
---

The ContextForge connector is a plugin for [ContextForge](https://github.com/IBM/mcp-context-forge), IBM's open-source MCP gateway (`contextforge-undenia`). Added once to the gateway's configuration, it sees every tool call of every agent: tools of federated MCP servers, and REST, gRPC and A2A services exposed as tools. Each call becomes an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of arguments and results leave ContextForge.

## Install

In the Python environment that runs ContextForge:

```bash
pip install contextforge-undenia      # Python 3.12 or 3.13, ContextForge 1.0.7+ (1.x)
```

## Configure

Add the plugin to `plugins/config.yaml`:

```yaml
plugins:
  - name: Undenia
    kind: contextforge_undenia.UndeniaPlugin
    hooks: [tool_pre_invoke, tool_post_invoke]
    mode: sequential
    priority: 1000
```

```bash
export PLUGINS_ENABLED=true
export PLUGINS_CONFIG_FILE=plugins/config.yaml
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
```

Give the plugin the highest `priority` number, so that it runs last. What is recorded is then what is really sent to the tool, after the changes of the other plugins. A call that another plugin refuses first does not run and is not recorded.

## What is recorded

| In ContextForge | In Undenia |
| --- | --- |
| A tool of a federated MCP server | `mcp.call` + `mcp.result` on server `mcp:<host>`: the tool's own name, its name in ContextForge, hashes of the arguments and the result, duration |
| A REST, gRPC or A2A tool | the same, on server `contextforge:local` |
| A failed call, a timeout | `mcp.result` with `status: error` and the HTTP status code when there is one, never the message |

Each event also carries the SHA-256 of the user and of the correlation id. The values never leave: ContextForge identifies users by their e-mail address.

## Which agent is recorded

The gateway or the sensor attributes every event to the ContextForge process or to its gateway token. The connector records one agent id for the whole gateway in `declared_agent_id`: `contextforge`, or the value of `UNDENIA_CONTEXTFORGE_AGENT_ID`. The user's hash tells the callers apart.

## Undenia outages

An Undenia outage never blocks or slows a tool call. Events go through a bounded queue and are sent in the background. The events that could not be sent are counted, and that number is chained in the following events (`connector_dropped`).

## Strict mode

When a call must not happen without evidence, turn on strict mode in the plugin's entry, and make ContextForge stop when the plugin cannot load:

```yaml
    config:
      strict: true
      strict_timeout: 2   # seconds
```

```bash
export PLUGINS_FAIL_ON_PLUGIN_ERROR=true
```

Each call is then declared before it runs. If Undenia does not accept the declaration in time, ContextForge refuses the call with the code `UNDENIA_NOT_RECORDED` and the tool is never reached. Without `PLUGINS_FAIL_ON_PLUGIN_ERROR`, ContextForge starts without a plugin that it cannot load, and the calls go through unrecorded.

## Limits

- Prompts and resources read through ContextForge are not recorded, only tool calls.
- Calls that reach a server without going through ContextForge are not seen.
- Don't tag the plugin `preview_safe`: dry runs would be recorded as calls.
