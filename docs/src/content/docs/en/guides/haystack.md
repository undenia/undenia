---
title: Haystack
description: Record every model call and tool call of Haystack pipelines and agents, with one line at start-up.
---

The Haystack connector (`undenia-haystack`) plugs into the tracing of [Haystack](https://haystack.deepset.ai), deepset's framework for retrieval and agent pipelines. Turned on once when your application starts, it sees every generator run and every tool call of every pipeline and agent. Each generator run becomes an `llm.request` and an `llm.response` event, and each tool call an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of messages, replies, tool arguments and results leave your application.

## Install

```bash
pip install undenia-haystack      # Python 3.11+, haystack-ai 2.30+ (2.x and 3.x)
```

## Configure

```python
import undenia_haystack
from haystack import Pipeline

tracer = undenia_haystack.enable()

pipeline = Pipeline(metadata={"name": "travel-desk"})
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
```

In a short script, call `tracer.close()` at the end: it sends the events still in the queue.

Haystack has one tracer at a time. If you already use one (OpenTelemetry, Datadog, Langfuse), set it up first, then call `enable()`: the connector keeps it and passes every span on to it.

## What is recorded

| In Haystack | In Undenia |
| --- | --- |
| A generator run, in a pipeline or an agent | `llm.request` + `llm.response`: model, provider when it is known, token counts, finish reason, hashes of the request and of the reply |
| A failed model call | `llm.response` with `status: error` and the exception class, never the message |
| A tool call of an agent or a `ToolInvoker` | `mcp.call` + `mcp.result` on the server `haystack:local`, with hashes of the arguments and of the result |
| A tool of an MCP server (`mcp-haystack`) | the same, on the server `mcp:<host>` or `mcp:stdio:<command>` |
| A failed tool call | `mcp.result` with `status: error` |
| A human confirmation of a tool call (Haystack 3.1+) | `approval.decided`: approved or denied, and whether the person changed the arguments |

You don't need `HAYSTACK_CONTENT_TRACING_ENABLED`. Leave it off: it sends the content in clear to other tracers.

## Which agent is recorded

The gateway or the sensor attributes every event to your application or to its gateway token. The connector adds a name in `declared_agent_id`: the name in the pipeline's metadata (`Pipeline(metadata={"name": "travel-desk"})`), else the name of the component that made the call, else `haystack`. `UNDENIA_HAYSTACK_DEFAULT_AGENT` changes that last value.

## Undenia outages

An Undenia outage never blocks a pipeline. Events go through a bounded queue and are sent in the background. The events that could not be sent are counted, and that number is chained in the following events (`connector_dropped`).

## Strict mode

When a call must not happen without evidence, turn on strict mode:

```python
undenia_haystack.enable(strict=True)      # or UNDENIA_HAYSTACK_STRICT=true
```

Each model call and tool call is then declared before it runs. If Undenia does not accept the declaration, `UndeniaStrictModeError` is raised and the call does not run. The declaration waits for at most two seconds (`timeout`); an async application waits with it.

## Limits

- Only what Haystack traces is seen. A generator or a tool that your own code calls directly is not recorded, nor are retrievers and embedders.
- The model's name comes with the reply: a failed call is recorded with `model: unknown`. In an agent of Haystack 3.x, the provider is unknown too.
- A confirmation strategy that never asks (`NeverAskPolicy`) also approves: the event names the strategy, and Haystack does not say whether a person was asked.
