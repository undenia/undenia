---
title: Vercel AI SDK
description: Record every model call and tool execution of a Vercel AI SDK application, with a middleware or with the AI SDK's OpenTelemetry telemetry.
---

The `@undenia/ai-sdk` connector plugs into the [Vercel AI SDK](https://github.com/vercel/ai) (`ai`). Its language model middleware turns each model call into an `llm.request` and an `llm.response` event, and its tool wrapper turns each tool execution into an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, answers, tool inputs and outputs leave your application.

## Install

```bash
npm install @undenia/ai-sdk
```

AI SDK 5, 6 or 7 (tested: 5.0.0, 6.0.352, 7.1.18, plus the latest release every week). Node.js 22 or newer, or an edge runtime (see below).

## Model calls and tools

```ts
import { openai } from "@ai-sdk/openai";
import { generateText, stepCountIs, wrapLanguageModel } from "ai";
import { undeniaMiddleware, withUndenia } from "@undenia/ai-sdk";

const model = wrapLanguageModel({
  model: openai("gpt-4o"),
  middleware: undeniaMiddleware({ agentId: "support-bot" }),
});

const { text } = await generateText({
  model,
  tools: withUndenia({ lookupInvoice }, { agentId: "support-bot" }),
  stopWhen: stepCountIs(5),
  prompt,
});
```

`streamText`, `generateObject`, `streamObject` and `ToolLoopAgent` work the same way: they all call the wrapped model. A streamed answer is recorded when the stream ends, with the hash of the assembled answer, which is the same hash as the same answer generated without streaming. To wrap every model of a provider, use `wrapProvider({ provider, languageModelMiddleware: undeniaMiddleware() })`.

Events go to the local sensor by default. To send them to the gateway:

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=$(undenia-gateway token --config gateway.yaml --agent web-app-1 --name "Invoice web app" --ttl 28800)
```

`UNDENIA_CA_FILE` points to a private CA. For your own settings, create a recorder: `const undenia = createUndenia({ endpoint, token, defaultAgentId, onError })`, then `undenia.middleware()` and `undenia.tools(...)`.

| Undenia event | When | Recorded |
| --- | --- | --- |
| `llm.request` | before the model is called | `provider` (`openai.chat`), `model`, `request_id`, `stream`, `body_sha256` of the call options (prompt, tools, settings) |
| `llm.response` | when the call ends | `tokens_in`, `tokens_out`, `finish_reason`, `response_id`, `response_model`, `tool_call_ids`, `duration_ms`, `body_sha256` of the answer; `error`, `status_code` when it failed |
| `mcp.call` | before a tool runs | `server` (`ai-sdk:local`), `tool`, `call_id` (the AI SDK's tool call id), `args_sha256` |
| `mcp.result` | when the tool returns or throws | `result_sha256`, `duration_ms`; `error` when it threw |

`tool_call_ids` in `llm.response` are the `call_id` of the `mcp.call` events that follow: they link the model's decision to the tool execution. For tools from an MCP client, pass the server's name: `withUndenia(await mcpClient.tools(), { server: "billing-mcp" })`. Provider-executed tools (web search run by the provider) have no `execute`; they are left as they are, and their results are part of the answer's hash.

## Serverless and edge runtimes

On Vercel Edge Functions, in Next.js edge routes and on Cloudflare Workers, the package selects its edge build by itself (`edge-light` and `workerd` export conditions; `@undenia/ai-sdk/edge` explicitly). It sends to the gateway over HTTPS with `fetch`: there is no local sensor there. Set `UNDENIA_ENDPOINT` and `UNDENIA_TOKEN`, or pass `endpoint` and `token` to `createUndenia`.

Serverless platforms may freeze the function once the response is sent. Flush before returning, or hand the flush to the platform:

```ts
import { after } from "next/server";
import { flushUndenia } from "@undenia/ai-sdk";

after(() => flushUndenia());       // Next.js
ctx.waitUntil(undenia.flush());    // Cloudflare Workers
```

## Which agent is recorded

The gateway or the sensor attributes each event to the application's process or to its gateway token. The connector also records the agent it claims as `declared_agent_id`: a call's `providerOptions: { undenia: { agentId } }` first, then the `agentId` option of `undeniaMiddleware` / `withUndenia`, then `ai-sdk`.

## OpenTelemetry instead of the middleware

The AI SDK can export its own spans, and `undenia-gateway` turns them into the same events without any Undenia package (see [OpenTelemetry](/en/guides/otel/)). With AI SDK 7:

```ts
import { LegacyOpenTelemetry } from "@ai-sdk/otel";

await generateText({ model, tools, prompt, telemetry: { functionId: "support-bot", integrations: [new LegacyOpenTelemetry({ tracer })] } });
```

with an OTLP/HTTP exporter pointed at the gateway:

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20$UNDENIA_TOKEN"
```

With AI SDK 5 or 6, use `experimental_telemetry: { isEnabled: true, functionId: "support-bot" }` and a registered tracer provider. `functionId` becomes the `declared_agent_id`. The difference: on this path the AI SDK puts prompts and answers on the spans by default, so they travel to the gateway, which hashes them on arrival and never stores them. Set `recordInputs: false` and `recordOutputs: false` to keep them in your process (the hashes are then of empty content). The middleware hashes in your process, works with the local sensor and on edge runtimes, and links tool calls to model calls by id.

## What leaves your application

The provider and model names, the request id, token counts, the finish reason, the response id, tool names and tool call ids, durations, error class names and HTTP status codes, and SHA-256 hashes of the call options, of the answer, of tool inputs and outputs and of error messages. Never a prompt, a system prompt, a tool definition, an answer, a tool input or output, an error message, or the call's HTTP headers.

## Failures and strict mode

A failure of Undenia never breaks or slows your application: events go to a bounded queue, errors are counted (`undenia.stats`) and passed to `onError`, and the model's and tools' own errors reach your code unchanged. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`). A strict mode that refuses a call Undenia could not record is planned.

## Strongest setup

The connector makes the application a witness: someone who controls it could remove the middleware. To also record what really left for the model provider, signed by construction, point the provider's `baseURL` at `undenia-gateway` with the agent's gateway token as API key (`createOpenAI({ baseURL: "https://gateway.example.com/openai/v1", apiKey: process.env.UNDENIA_TOKEN })`), and run the local sensor where you can.

## Limits

- Image, embedding, speech and transcription models are not recorded by the middleware (only language models).
- A tool run outside the AI SDK, or a model called without the wrapped model, is not seen.
- With AI SDK 5 and 6, `streamText` runs tools while the step's stream is still open: `mcp.call` can come before that step's `llm.response`. Use `tool_call_ids` to link them, not the order.
- A streamed answer larger than 32 MiB (`maxStreamBytes`) is recorded with `response_too_large` instead of its hash.
