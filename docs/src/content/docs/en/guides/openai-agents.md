---
title: OpenAI Agents SDK
description: Record every model call, tool call, MCP call, handoff and guardrail of agents built with the OpenAI Agents SDK, in Python or JavaScript.
---

The OpenAI Agents SDK connector is a tracing processor for the [OpenAI Agents SDK](https://github.com/openai/openai-agents-python), in Python (`openai-agents-undenia`) and in JavaScript/TypeScript (`@undenia/openai-agents`). Each model call becomes an `llm.request` and an `llm.response` event, and each tool or MCP call an `mcp.call` and an `mcp.result` event. Handoffs and guardrails are recorded on the next events, and a guardrail that stops a run is recorded as a denied approval. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, answers, tool arguments and results leave your application.

## Install

```bash
pip install openai-agents-undenia       # Python 3.11+, openai-agents 0.17+
npm install @undenia/openai-agents      # Node.js 22+, @openai/agents 0.20+
```

## Python

```python
from agents import add_trace_processor
from openai_agents_undenia import UndeniaTracingProcessor

add_trace_processor(UndeniaTracingProcessor())
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
```

`openai_agents_undenia.install(exclusive=True)` does the same from the environment and replaces the SDK's default export to the OpenAI traces dashboard.

## JavaScript and TypeScript

```ts
import { addTraceProcessor } from "@openai/agents";
import { UndeniaTracingProcessor } from "@undenia/openai-agents";

addTraceProcessor(new UndeniaTracingProcessor());
```

The JavaScript SDK turns tracing off when `NODE_ENV` is `test`. Call `setTracingDisabled(false)` if you want evidence from test runs.

## What is recorded

| In the Agents SDK | In Undenia |
| --- | --- |
| A model call (Responses API, Chat Completions, LiteLLM models, transcription, speech) | `llm.request` + `llm.response`: model, provider, token counts, hashes of the input and of the answer |
| A function tool | `mcp.call` + `mcp.result` on the server `openai-agents:local`, hashes of the arguments and of the result |
| An MCP tool, an MCP tool listing | `mcp.call` + `mcp.result` on the MCP server's name |
| A handoff | `handoff_from` and `handoff_to` on the receiving agent's first call |
| A guardrail | its name in `guardrails` on the next events; if its tripwire fires, also an `approval.decided` with decision `denied` |
| A failure | `error` on the second event: the SDK's error label (`Error getting response`, `Error running tool`…) or just `error`, never the message |

## Which agent is recorded

The gateway or the sensor attributes each event to your application's process or to its gateway token. The connector records the agent behind the call as `declared_agent_id`: the name of the enclosing agent (`Agent(name=...)`), else the workflow name, else `openai-agents`.

## Sensitive data off

With `trace_include_sensitive_data=False` (`traceIncludeSensitiveData: false` in JavaScript), the Agents SDK never gives prompts, answers or tool data to processors. The connector still records each call, its model, its token counts and its outcome, with `content_withheld: true` and the hash of empty bytes, so a reader can tell that the content was not traced on purpose.

## Failures of Undenia

By default, a failure of Undenia never blocks or slows your agents. Events go into a bounded queue and are sent in the background. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Strict mode

Strict mode refuses a model call or a tool call when Undenia cannot record it, instead of letting it run without evidence. In Python, turn it on with `UNDENIA_OPENAI_AGENTS_STRICT=true` (or `install(strict=True)`) and pass the connector's run hooks to each run:

```python
processor = openai_agents_undenia.install()  # strict when UNDENIA_OPENAI_AGENTS_STRICT=true
result = await Runner.run(agent, "...", hooks=processor.run_hooks())
```

Before each model call and each tool call, the hooks declare the request to Undenia and wait for it to be accepted, for at most `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` seconds (default 2). If Undenia does not accept it, the run stops with `UndeniaStrictModeError` and the call never runs. Each call is still recorded once: the request before the call, the response when its span ends. If you have your own run hooks, pass them as `processor.run_hooks(my_hooks)`. Without strict mode the hooks only pass calls on, so you can always pass them. Agents used as tools are covered when you pass the hooks to `as_tool(..., hooks=...)`.

In JavaScript, turn it on the same way (`UNDENIA_OPENAI_AGENTS_STRICT=true` or `strict: true`) and wrap your agents' models, since the JavaScript SDK does not wait for its run hooks:

```ts
const processor = new UndeniaTracingProcessor(); // strict when UNDENIA_OPENAI_AGENTS_STRICT=true
setTraceProcessors([processor]);
// Agents whose model is a name:
const runner = new Runner({ modelProvider: processor.modelProvider(new OpenAIProvider()) });
// Agents whose model is a Model object:
const agent = new Agent({ name: "Analyst", model: processor.wrapModel(myModel), tools: [lookup] });
```

The wrapper declares each model request before it is sent, and every tool call of the model's answer before the runner sees it. If Undenia does not accept a declaration within `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` seconds, the run stops with `UndeniaStrictModeError`: the request is never sent, or none of the tool calls run. A model that is not wrapped is not gated: the processor counts such calls in `stats.strictUnmatched` and reports the first one through `onError`. See the [package README](https://github.com/undenia/undenia/tree/main/integrations/openai-agents/js#strict-mode) for the details.

## Strongest setup

The connector makes your application a witness. Someone who controls it could leave calls out. To also record what really left for the provider, signed by construction, point the agents' OpenAI client at `undenia-gateway`:

```python
from openai import AsyncOpenAI
from agents import set_default_openai_client

set_default_openai_client(AsyncOpenAI(base_url="https://gateway.example.com/openai/v1", api_key=gateway_token))
```

The gateway records each call it forwards, and the connector adds which agent, tool, handoff and guardrail were involved. The repository's end-to-end test runs exactly this setup and checks the export with both verifiers.

## Limits

- Tools run by OpenAI itself (web search, file search, code interpreter) have no tool span: they are covered by the hash of the model's answer only.
- With sensitive data off, Responses API events carry `model: "unknown"`, and in JavaScript no token counts: the SDK only has them in the response it withholds.
- The connector only knows what the Agents SDK traces. A model call made outside the SDK, or with tracing disabled, is not recorded.
