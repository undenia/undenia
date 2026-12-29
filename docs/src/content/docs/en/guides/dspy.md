---
title: DSPy
description: Record every language model call and tool call of DSPy programs, with one line at start-up.
---

The DSPy connector (`dspy-undenia`) is a callback for [DSPy](https://dspy.ai), the framework that writes prompts from modules and signatures. Turned on once when your application starts, it sees every call to a language model and every tool call of every program. Each model call becomes an `llm.request` and an `llm.response` event, and each tool call an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, answers, tool arguments and results leave your application.

## Install

```bash
pip install dspy-undenia      # Python 3.11+, dspy 3.0+
```

## Configure

```python
import dspy
import dspy_undenia

dspy_undenia.enable()
dspy.configure(lm=dspy.LM("openai/gpt-5-mini"))
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
```

In a short script, call `dspy_undenia.disable()` at the end: it sends the events still in the queue.

`enable()` keeps your other callbacks. With DSPy 3.4 and older, call it after any `dspy.configure(callbacks=[...])`, which replaces the list.

If the LiteLLM connector is on in the same process, use `enable(models=False)`: DSPy 3.4 and older go through LiteLLM, and each model call would be recorded twice.

## What is recorded

| In DSPy | In Undenia |
| --- | --- |
| A call to a language model | `llm.request` + `llm.response`: model, provider, token counts, finish reason, hashes of the request and of the answer |
| An answer taken from DSPy's cache | the same, with `cached: true` and no token |
| A failed model call | `llm.response` with `status: error` and the exception class, never the message |
| A tool call, by `dspy.ReAct`, by your code or from a DSPy interpreter | `mcp.call` + `mcp.result` on the server `dspy:local`, with hashes of the arguments and of the result |
| A failed tool call | `mcp.result` with `status: error` |

## Which agent is recorded

The gateway or the sensor attributes every event to your application or to its gateway token. The connector adds a name in `declared_agent_id`: the class of the outermost module (`TravelDesk`, `ReAct`), else `dspy`. `UNDENIA_DSPY_AGENT_ID` sets one name for every program.

## Undenia outages

An Undenia outage never blocks a program. Events go through a bounded queue and are sent in the background. The events that could not be sent are counted, and that number is chained in the following events (`connector_dropped`).

## Limits

- There is no strict mode: DSPy ignores the errors of a callback, so the connector cannot stop a call. When a model call must not happen without evidence, send it through `undenia-gateway` with `api_base`.
- With `disable_history=True`, the token counts and the exact model can be missing.
- DSPy keeps no address for the tools of an MCP server: they are recorded on the server `mcp:unknown`.
- Retrievers and embedders are not recorded.
