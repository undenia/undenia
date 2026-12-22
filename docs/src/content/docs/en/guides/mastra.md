---
title: Mastra
description: Record every model call and tool call of your Mastra agents and workflows.
---

The `@undenia/mastra` package is an observability exporter for [Mastra](https://mastra.ai). Each model call of an agent becomes an `llm.request` and an `llm.response` event; each tool call (Mastra tool, MCP tool, tool run by the provider) becomes an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, responses, tool arguments and results leave your process.

## Install

```bash
npm install @undenia/mastra @mastra/observability
```

Mastra 1.0 or newer (`@mastra/core` and `@mastra/observability` 1.x), Node.js 22 or newer.

```ts
import { Mastra } from "@mastra/core";
import { Observability } from "@mastra/observability";
import { UndeniaExporter } from "@undenia/mastra";

export const mastra = new Mastra({
  agents: { weatherAgent },
  workflows: { weatherWorkflow },
  observability: new Observability({
    configs: {
      undenia: { serviceName: "my-app", exporters: [new UndeniaExporter()] },
    },
  }),
});
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock (default)
export UNDENIA_TOKEN=<gateway token>
```

You can keep your other exporters (Mastra Studio, Langfuse, OpenTelemetry…) in the same `exporters` list. In a short-lived script or a serverless function, call `await mastra.shutdown()` (or `await exporter.flush()`) before the process ends, as for any Mastra exporter.

## What is recorded

| Mastra | Undenia |
| --- | --- |
| Each call to the model provider (`model_inference` span; `model_step` on Mastra versions without it) | `llm.request` + `llm.response`: provider, model, token counts, finish reason, hashes of the prompt and of the response |
| Mastra tool (`createTool`) | `mcp.call` + `mcp.result` with `server: "mastra:local"` |
| MCP tool (`@mastra/mcp`) | `mcp.call` + `mcp.result` with the MCP server's name |
| Tool run by the provider (web search, code execution) | `mcp.call` + `mcp.result` with `server: "mastra:provider"` |
| Workflow and step | `workflow` and `step` on the events of the calls made inside them |

A failed call is recorded with `error` (the error class, such as `AI_APICallError`, never its message). A call whose content you hid with `tracingOptions: { hideInput: true, hideOutput: true }` is recorded with `content_withheld: true`.

## Model calls through the gateway

The exporter records what Mastra saw. To also record what really left for the model provider, signed by the gateway with its own key, point the model at `undenia-gateway`, with the gateway token as API key. The provider key then never reaches the application.

```ts
new Agent({
  id: "weather-agent",
  name: "Weather Agent",
  instructions: "…",
  model: { id: "openai/gpt-4o-mini", url: "https://gateway.example.com/openai/v1", apiKey: process.env.UNDENIA_TOKEN },
});
```

## Which agent is recorded

The gateway or the sensor attributes each event to your process or to its gateway token. The exporter also records the Mastra agent behind the call (its `id`, and its `name` as the display name) as `declared_agent_id`. A tool called directly by a workflow step is recorded under the workflow's id. Change the order with `agentFrom: ["workflow", "agent"]`, and the fallback with `defaultAgentId` (default `mastra`).

## Failures

A failure of Undenia never breaks or slows Mastra. Mastra does not wait for its exporters, the exporter catches all its errors and counts them (`exporter.stats`, and `onError` if you pass one), and events wait in a bounded queue. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

There is no strict mode: an exporter receives spans while or after the call runs, so it cannot refuse a call. To be sure every model call is recorded, route the models through `undenia-gateway` as shown above.

## What leaves your process

The agent id and name, the workflow and step ids, the tool and MCP server names, the model and provider names, span and trace ids, timestamps, token counts, the finish reason, the error class, and SHA-256 hashes of the prompt, the response, the tool arguments and the tool result. Never the instructions, a prompt, an answer, an argument, a result, an error message, Mastra's `metadata` or request context.

## OpenTelemetry instead

Mastra's OpenTelemetry exporter (`@mastra/otel-exporter`) can also send to the gateway's [OTLP receiver](/en/guides/otel/), which hashes content when it receives it. Use it if you cannot add a package to the application. The native exporter is preferred: with OpenTelemetry, prompts and responses travel in clear to the gateway (and through any collector on the way), and the workflow, step and MCP server are lost.

## Strongest setup

The exporter makes Mastra a witness: someone who controls the application could remove it. Route model calls through `undenia-gateway` too, and run the local sensor on the machine, which observes processes and files on its own.

## Limits

- The prompt hash is the hash of the prompt as Mastra records it on the span (a message list where earlier tool calls are summarised), not of the HTTP body: it will not equal the hash the gateway records for the same call.
- Tools that run in a browser client (`client_tool_call` spans) are not recorded: their result is not on the span.
- Hashes of short or guessable content (a yes/no answer, a small number) can be found by trying values.
- Mastra 0.x is not supported.
