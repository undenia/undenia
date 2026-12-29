---
title: Open WebUI
description: Record every exchange with a model and every tool call of Open WebUI with a filter function, by hash, without changing how people chat.
---

[Open WebUI](https://github.com/open-webui/open-webui) is a self-hosted chat interface whose models can use tools. The Undenia filter is one Python file that an administrator adds to it. Each exchange becomes an `llm.request` and an `llm.response` event, each tool call an `mcp.call` and an `mcp.result` event, chained and signed by the local sensor or by `undenia-gateway`. Messages, arguments and results are reduced to SHA-256 hashes inside Open WebUI.

Tested in a real Open WebUI 0.11.4 and 0.14.3, and with the latest release every week.

## Install

1. In Open WebUI, open **Admin Panel → Functions** and create a new function.
2. Paste the content of [`undenia_filter.py`](https://github.com/undenia/undenia/blob/main/integrations/open-webui/undenia_filter.py) and save. Open WebUI installs the `undenia` package it needs.
3. Turn the function on, and make it **global** so that it applies to every model.

A server without internet access (`OFFLINE_MODE`) does not install packages: add `undenia` to its image first.

## Configure

Issue a gateway token (`undenia-gateway token --agent open-webui-prod`), then either fill the settings of the function (`endpoint`, `token`), or set two variables on the Open WebUI server:

```bash
UNDENIA_ENDPOINT=https://gateway.example.com
UNDENIA_TOKEN=<gateway token>
```

Settings are kept in Open WebUI's database; variables are not. With neither, events go to the sensor on the same machine.

| Setting | Default | What it does |
| --- | --- | --- |
| `endpoint`, `token` | empty | where to send events; empty means the variables above |
| `agent_id` | `open-webui` | the name of this installation in the events |
| `record_user` | off | adds the SHA-256 of the user's identifier |
| `priority` | 1000 | high, so that Undenia sees messages after the other filters |

## What is recorded

| In Open WebUI | Undenia events |
| --- | --- |
| a message sent to a model, from the browser or the API | `llm.request`: model, chat, hash of the messages |
| its answer | `llm.response`: hash, token counts, duration, number of calls to the provider (`model_calls`) |
| a tool call, from a workspace toolkit or an MCP server | `mcp.call` + `mcp.result`: tool, server, hashes of the arguments and of the result, duration |
| a tool that fails | the same, with `error: tool_failed` |

A model of your workspace is recorded with its base model in `model` and its own name in `workspace_model`. The user is never recorded unless you turn `record_user` on, and then only as a hash.

## Undenia outages

The filter never changes a message and never blocks one. Events wait in memory and are sent again for a short time; if some are lost, the next event says how many (`connector_dropped`).

## Limits

- An answer that uses tools takes several calls to the model. They are one exchange here, with their number and the total of their tokens.
- A model call that fails leaves an `llm.request` without an answer.
- Calls that Open WebUI makes by itself, such as chat titles, do not go through filters.
- An administrator can turn the filter off. To record what really leaves for the provider, titles included, also set the address of the OpenAI connection to `https://gateway.example.com/openai/v1` with the gateway token as its key, and [prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
