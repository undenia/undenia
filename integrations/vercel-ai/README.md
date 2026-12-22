# @undenia/ai-sdk

[![Tested with Vercel AI SDK 5.0.0 to latest](https://img.shields.io/badge/tested%20with%20Vercel%20AI%20SDK-5.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#vercel-ai-sdk) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-vercel-ai.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-vercel-ai.yml?query=event%3Aschedule)

[Undenia](https://undenia.com) connector for the [Vercel AI SDK](https://github.com/vercel/ai): a language model middleware and a tool wrapper that record every model call and every tool execution of your application as tamper-evident evidence. Only SHA-256 hashes of prompts, answers, tool inputs and outputs leave the process. The local Undenia sensor or `undenia-gateway` chains and signs the events; the connector never signs anything.

| AI SDK | Undenia event | What is recorded |
| --- | --- | --- |
| `wrapGenerate` / `wrapStream`, before the call | `llm.request` | `provider` (`openai.chat`), `model`, `request_id`, `stream`, `body_sha256` of the call options |
| the result, or the end of the stream | `llm.response` | `tokens_in`, `tokens_out`, `finish_reason`, `response_id`, `response_model`, `tool_call_ids`, `duration_ms`, `body_sha256` of the answer; `error`, `error_message_sha256`, `status_code` on failure |
| wrapped tool `execute`, before it runs | `mcp.call` | `server` (`ai-sdk:local`), `tool`, `call_id` (the AI SDK's `toolCallId`), `args_sha256` |
| its result, error, or last streamed result | `mcp.result` | `result_sha256`, `duration_ms`, `preliminary_results`; `error`, `error_message_sha256` on failure |

Every event also carries `via: {"name": "ai-sdk", "version": "<ai version>"}`. `tool_call_ids` in `llm.response` are the `call_id` of the `mcp.call` events that follow.

## Install

```bash
npm install @undenia/ai-sdk
```

AI SDK 5, 6 or 7 (tested: 5.0.0, 6.0.352 and 7.1.18, plus the latest release every week). Node.js 22 or newer, or an edge runtime.

## Use

```ts
import { openai } from "@ai-sdk/openai";
import { generateText, stepCountIs, wrapLanguageModel } from "ai";
import { undeniaMiddleware, withUndenia } from "@undenia/ai-sdk";

const model = wrapLanguageModel({ model: openai("gpt-4o"), middleware: undeniaMiddleware({ agentId: "support-bot" }) });

const { text } = await generateText({
  model,
  tools: withUndenia({ lookupInvoice }, { agentId: "support-bot" }),
  stopWhen: stepCountIs(5),
  prompt,
});
```

`streamText`, `generateObject`, `streamObject` and `ToolLoopAgent` call the wrapped model too. A streamed answer is hashed once assembled; its hash is the same as the same answer generated without streaming. `wrapProvider({ provider, languageModelMiddleware: undeniaMiddleware() })` wraps every model of a provider. A runnable example is in [`examples/quickstart.mjs`](examples/quickstart.mjs).

Your own settings:

```ts
import { createUndenia } from "@undenia/ai-sdk";

const undenia = createUndenia({ endpoint: "https://gateway.example.com", defaultAgentId: "support-bot", onError: console.warn });
const model = wrapLanguageModel({ model: openai("gpt-4o"), middleware: undenia.middleware() });
const tools = undenia.tools({ lookupInvoice }, { server: "billing-mcp" });
// ...
await undenia.close();
```

| Option (`createUndenia`) | Default | Meaning |
| --- | --- | --- |
| `endpoint` | `UNDENIA_ENDPOINT`, then the local sensor (`unix:///run/undenia/sdk.sock`, `unix:///var/run/undenia/sdk.sock` on macOS, `pipe://undenia-sdk` on Windows) | or `https://<gateway>` |
| `token` | `UNDENIA_TOKEN` | gateway token (`UNDENIA_CA_FILE` for a private CA) |
| `defaultAgentId` | `ai-sdk` | claimed agent when none is given |
| `onError` | none | called with a short message (never content) on each internal error |
| `maxClients` | 256 | SDK clients kept, one per agent id |
| `maxStreamBytes` | 32 MiB | streamed answer kept in memory to hash it |
| `clientOptions` | SDK defaults | `queueSize`, `batchSize`, `flushIntervalMs`, `maxRetries`, `timeoutMs` |
| `transport`, `clientFactory` | | your own transport or SDK clients |

Per call: `undenia.middleware({ agentId, agentName })`, `undenia.tools(tools, { agentId, agentName, server })`, and `providerOptions: { undenia: { agentId } }` in `generateText` / `streamText` to name the agent of one call.

## Edge runtimes and serverless

`@undenia/ai-sdk` resolves to its edge build on Vercel Edge Functions, Next.js edge routes (`edge-light`) and Cloudflare Workers (`workerd`); import `@undenia/ai-sdk/edge` explicitly elsewhere (Deno, Bun). It imports no Node.js module and sends to `undenia-gateway` with `fetch` (`FetchTransport`): set `UNDENIA_ENDPOINT` / `UNDENIA_TOKEN` or pass `endpoint` / `token`. Platforms may freeze the function after the response: `await undenia.flush()` before returning, or `waitUntil(undenia.flush())` / Next.js `after(() => flushUndenia())`.

## OpenTelemetry instead

The AI SDK's own telemetry can go straight to the gateway's OTLP receiver, without this package: AI SDK 7 `telemetry: { functionId, integrations: [new LegacyOpenTelemetry({ tracer })] }` (`@ai-sdk/otel`), AI SDK 5 and 6 `experimental_telemetry: { isEnabled: true, functionId }`, with `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://<gateway>/v1/otlp/traces`. Prompts and answers then travel on the spans to the gateway (which hashes them at reception) unless `recordInputs` / `recordOutputs` are off. See the [guide](https://docs.undenia.com/en/guides/vercel-ai/) for the comparison; `e2e/otel-app.mjs` is a working example.

## Failures

A failure of Undenia never breaks or slows the application: `emit` only enqueues (bounded queue), every connector step is guarded, errors are counted in `undenia.stats` and passed to `onError`, and the model's and the tools' own errors reach your code unchanged. Events that could not be sent are counted and the count is chained in the next events as `connector_dropped`. Strict mode (refuse a call Undenia could not record) is planned once the TypeScript SDK has `Client.sendNow()`.

## What leaves the process

Provider and model names, request and response ids, token counts, finish reason, tool names and tool call ids, durations, error class names and HTTP status codes, and SHA-256 hashes of the call options (without `abortSignal` and `headers`), of the answer, of tool inputs and outputs and of error messages. Never a prompt, a system prompt, a tool definition, an answer, a tool input or output, an error message, or HTTP headers.

## Development

```bash
(cd ../../sdks/typescript && pnpm install && pnpm build)
pnpm install
pnpm check                                         # typecheck, lint, tests with coverage, build
pnpm capture                                       # re-record test/fixtures/ai-<version>.json
node e2e/run.mjs --bin-dir ../../target/debug      # end to end through undenia-gateway
```

| Path | What |
| --- | --- |
| `src/mapping.ts` | pure mapping: hashes, call options, stream assembly, events |
| `src/core.ts` | the recorder: middleware, tool wrapper, clients, failure isolation |
| `src/index.ts`, `src/edge.ts` | Node.js and edge entry points |
| `src/fetch-transport.ts` | `fetch` transport to the gateway (edge) |
| `test/fixtures/` | what AI SDK 5.0.0, 6.0.352 and 7.1.18 hand to a middleware and to tools (captured, content replaced by markers) |
| `test/integration.test.ts` | the real AI SDK and `@ai-sdk/openai` against a fake provider |
| `test/noleak.test.ts` | property test: no content in any event |
| `e2e/` | end to end: connector and OpenTelemetry path through `undenia-gateway`, export verified by three verifiers |

Design: [`design/0016-vercel-ai-sdk-connector.md`](../../design/0016-vercel-ai-sdk-connector.md).

## License

Apache-2.0. See [LICENSE](LICENSE).
