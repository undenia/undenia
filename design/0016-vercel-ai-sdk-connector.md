# 0016 — Vercel AI SDK connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: pull request for #67 (connector shortlist: RFC #19)

## Summary

`@undenia/ai-sdk` is an npm package for the [Vercel AI SDK](https://github.com/vercel/ai) (`ai`) with two entry points into the application, both a few lines long:

- `undeniaMiddleware()`, a **language model middleware** for `wrapLanguageModel`, declares `llm.request` before each model call and `llm.response` when it ends (for a streamed call, once the stream is assembled);
- `withUndenia(tools)` wraps the `execute` function of each tool and declares `mcp.call` / `mcp.result` (SPEC §6), with `server` = `ai-sdk:local` for local tools.

Prompts, messages, tool definitions, answers, tool inputs and outputs are reduced to SHA-256 before they leave the process. Events go to the local sensor or to `undenia-gateway` through the TypeScript SDK (`@undenia/sdk/node`), or, on edge runtimes, to the gateway over HTTPS with `fetch`. The connector never signs anything.

A second path needs no package at all: the AI SDK's own OpenTelemetry telemetry, exported to the gateway's OTLP receiver (#51, design 0002), which already maps the `ai.*` attributes. This design documents it, and the end-to-end test exercises it next to the connector.

## Motivation

The AI SDK is the most used AI toolkit in the TypeScript web ecosystem (Next.js routes, edge functions, agents built with `generateText` / `streamText` / `ToolLoopAgent`). Teams that ship it want to prove afterwards what their agents asked the model, what the model answered and which tools ran, on whose behalf, by hash, without changing how the team writes code. A middleware and a tool wrapper are the AI SDK's own extension points: one line each.

## Versions

- Tested: **ai 7.1.18** (latest release on npm on 22 December 2026, `@ai-sdk/provider` 4.0.43, `LanguageModelV4`), **ai 6.0.352** (latest of the 6.x line, `LanguageModelV3`) and **ai 5.0.0** (`LanguageModelV2`). The fixtures were captured from all three.
- Lowest supported: **ai 5.0.0** (31 July 2025): it introduced the current middleware shape (`wrapGenerate` / `wrapStream` with `doGenerate`, `doStream`, `params`, `model`), content arrays in generate results and the `text-start` / `text-delta` / `text-end` stream parts. AI SDK 4 and older (`LanguageModelV1`) are not supported: their results and stream parts differ and the 4.x line is no longer maintained.
- `peerDependencies`: `ai >=5.0.0 <8`. The connector imports nothing from `ai` at run time; it reads members by name, so the same code serves the three specification versions.
- CI runs the tests on 5.0.0 (with `@ai-sdk/openai` 2.0.0), on the 6.x line (`ai@6`, `@ai-sdk/openai@3`), on the locked 7.1.18 and on the latest release, and weekly (#67).
- Node.js 22 or newer (tested on 22 and 24): the AI SDK 7 needs it, Node.js 20 is out of support, and the test toolchain (vitest 5, tsup 9) needs 22.

## Phase 0 findings (verified on 5.0.0, 6.0.352 and 7.1.18)

Payloads were captured by `test/capture.test.ts` (`pnpm capture`): the real AI SDK and the real `@ai-sdk/openai` provider run against a fake OpenAI-compatible provider on loopback, with a recording middleware and recording tools. They are stored, content replaced by markers, in `integrations/vercel-ai/test/fixtures/ai-<version>.json`, one file per release, seven scenarios each: a model call, a streamed model call, a model call that asks for a tool (generated and streamed), a failing tool, a failed model call (generated and streamed).

| Hook | Seen | Used |
| --- | --- | --- |
| `wrapGenerate({ doGenerate, doStream, params, model })` | every `generateText` step, `generateObject` | `params` (call options: `prompt`, `tools`, `toolChoice`, settings, `providerOptions`; plus `abortSignal`, `headers`), `model.provider` (`openai.chat`), `model.modelId`; the result's `content` array, `finishReason`, `usage`, `response.id` / `response.modelId` |
| `wrapStream(...)` | every `streamText` step, `streamObject` | same `params` (plus `includeRawChunks`); the result's `stream` of parts: `stream-start`, `response-metadata`, `text-*`, `reasoning-*`, `tool-input-*`, `tool-call`, `file`, `source`, `finish` (usage, finish reason), `error`, `raw` |
| tool `execute(input, { toolCallId, messages, abortSignal, ... })` | each tool execution run by the AI SDK | `input`, `toolCallId` (the id in the model's `tool-call` part), the returned value, a thrown error, or an `AsyncIterable` of preliminary results whose last value is the result |

Differences between releases, all handled by reading members by name:

| | ai 5 (`V2`) | ai 6 (`V3`) | ai 7 (`V4`) |
| --- | --- | --- | --- |
| middleware version member | `middlewareVersion?: 'v2'` | `specificationVersion: 'v3'` | `specificationVersion: 'v4'` |
| `usage` | `{ inputTokens: 11, outputTokens: 3, totalTokens }` | `{ inputTokens: { total, noCache, cacheRead }, outputTokens: { total, text, reasoning } }` | as 6 |
| `finishReason` | `"stop"` | `{ unified: "stop", raw: "stop" }` | as 6 |
| tool context | `experimental_context` | `experimental_context` | `context` |

`wrapLanguageModel` does not read the middleware's version member at run time (checked in the three releases' `doWrap`); it only matters to TypeScript. The middleware's type declares it as `any` (with `wrapGenerate` / `wrapStream` typed loosely) so that the same object type-checks against `LanguageModelV2Middleware`, `V3` and `V4`: `tsc` was run on the tests with each release installed.

Ordering: with ai 7, `streamText` runs a tool after the step's stream ended, so the events come in call order; ai 5 and 6 run the tool while the stream is still open, so `mcp.call` / `mcp.result` can come before the step's `llm.response`. The link between them is the tool call id, not the order (see the mapping).

An application that stops reading `streamText` early does not cancel the model stream at once: the AI SDK drains or cancels it shortly afterwards, and `llm.response` is declared then.

Telemetry: the middleware does not see `experimental_telemetry` / `telemetry.functionId` (it is not part of the call options), so it cannot name the agent from it. The OpenTelemetry path does (below). AI SDK 7 also publishes a `diagnostics_channel` tracing channel (`AI_SDK_TELEMETRY_TRACING_CHANNEL`); it carries the same span data as the telemetry integrations and is left for later.

## Design

### Package and entry points

`integrations/vercel-ai/`, npm `@undenia/ai-sdk`, ESM and CommonJS, built with tsup like the other TypeScript connectors. Runtime dependency: `@undenia/sdk` only.

| Import | Runtime | Default destination |
| --- | --- | --- |
| `@undenia/ai-sdk` | Node.js | `UNDENIA_ENDPOINT`, else the local sensor (`unix:///run/undenia/sdk.sock`, macOS `unix:///var/run/undenia/sdk.sock`, Windows `pipe://undenia-sdk`); token `UNDENIA_TOKEN`, private CA `UNDENIA_CA_FILE` (the SDK's `createClient`) |
| `@undenia/ai-sdk/edge`, also selected by the `edge-light` (Vercel Edge, Next.js) and `workerd` (Cloudflare) export conditions | edge runtimes | `UNDENIA_ENDPOINT` / `UNDENIA_TOKEN` when the runtime exposes `process.env`, or the `endpoint` / `token` options; must be `https://` (the gateway) |

```ts
import { undeniaMiddleware, withUndenia } from "@undenia/ai-sdk";

const model = wrapLanguageModel({ model: openai("gpt-4o"), middleware: undeniaMiddleware({ agentId: "support-bot" }) });
const result = await generateText({ model, tools: withUndenia({ lookup }, { agentId: "support-bot" }), prompt });
```

`createUndenia(options)` returns a recorder (`middleware()`, `tools()`, `tool()`, `flush()`, `close()`, `stats`) for applications that want their own settings; `undeniaMiddleware` / `withUndenia` use a process-wide recorder configured from the environment.

### Mapping to SPEC §6

| AI SDK | Undenia kind | `data` |
| --- | --- | --- |
| `wrapGenerate` / `wrapStream`, before calling the model | `llm.request` | `provider` (`model.provider`, e.g. `openai.chat`), `model` (`model.modelId`), `request_id` (a UUIDv7 per call), `body_sha256` (the call options, see below), `tokens_in` = `tokens_out` = 0, `stream` |
| the result, or the end of the stream | `llm.response` | the same `provider`, `model`, `request_id`, `stream`; `body_sha256` (the response content), `tokens_in`, `tokens_out` (`usage`), `finish_reason` (unified), `response_id`, `response_model`, `tool_call_ids` (ids of the `tool-call` parts, at most 64), `duration_ms`; on failure `error` (class name), `error_message_sha256`, `status_code` (provider HTTP status); `aborted` when the reader cancelled the stream; `response_too_large` past the memory limit |
| wrapped `execute`, before it runs | `mcp.call` | `server` (`ai-sdk:local`, or the `server` option), `tool` (the key in the tool set), `call_id` (the AI SDK's `toolCallId`), `args_sha256` |
| its result, error, or the end of its output stream | `mcp.result` | the same, plus `result_sha256`, `duration_ms`; `preliminary_results` (count) for streaming tools; `error`, `error_message_sha256` when it threw; `aborted` when the AI SDK stopped reading its output stream |

Every event carries `via: {"name": "ai-sdk", "version": "<ai version>"}` (read from the installed `ai` package; on edge runtimes from the `aiVersion` option or `UNDENIA_AI_SDK_VERSION`). Never `source`.

**What is hashed.**

- `llm.request.body_sha256`: SHA-256 of the JCS of the call options the model receives, without `abortSignal` and `headers` (per-call HTTP headers may hold credentials; a hash of a credential is still a fingerprint of it). Bytes in prompts (images, files) are replaced by their own SHA-256 first; URLs by their string.
- `llm.response.body_sha256`: SHA-256 of the JCS of the response `content` array (text, reasoning, tool calls, files, sources), without `providerMetadata`. A streamed response is assembled into the same array (text and reasoning deltas joined per id, other parts kept whole), so **a streamed and a generated answer with the same content have the same hash** (tested on the fixtures and end to end). The assembled stream is held in memory only until it is hashed, at most `maxStreamBytes` (32 MiB by default); past it, `response_too_large: true` and the hash of empty bytes.
- `args_sha256` / `result_sha256`: SHA-256 of the input and of the returned value (a string as UTF-8, anything else as JCS), so a reader with the content can check it.
- Absent content (failed call, failed tool): SHA-256 of empty bytes.
- Error messages can quote the prompt or the tool's input: only their hash is kept, with the error class name (`AI_APICallError`, `TypeError`, ...) and the provider's HTTP status.

The hashes are computed by the connector with the SDK's JCS and SHA-256 (the same bytes as `contentSha256` for plain data, without its 32-level nesting limit). Nothing else is copied: no tool descriptions or schemas, no messages count, no headers, no provider metadata.

### Settle: Edge runtimes

The TypeScript SDK's Node.js transports (Unix socket, named pipe, `node:https` with TLS 1.3 minimum and mTLS) need Node.js. On edge runtimes there is no local sensor to reach anyway, so:

- `@undenia/ai-sdk/edge` imports no Node.js module (checked on the build output) and sends to the gateway's `POST /v1/declared` with a `FetchTransport` (same body and headers as the SDK's `HttpsTransport`; `redirect: "manual"`; credentials in the URL refused; token never in errors; per-request timeout with `AbortController`; 408/425/429/5xx retryable). TLS version and certificate checks are the platform's: no private CA, no mTLS there.
- The package's `edge-light` and `workerd` export conditions select it automatically, so `import { undeniaMiddleware } from "@undenia/ai-sdk"` works unchanged in a Next.js edge route.
- Serverless and edge platforms freeze or end the process after the response: the SDK's background sender may not get to run. The guide tells users to `await undenia.flush()` before returning, or to pass it to `waitUntil` (`after()` in Next.js). The SDK's timers are `unref`'d and never keep a Node.js process alive.

### Settle: tool calls that are not MCP calls

The AI SDK's tools are local functions (or provider-executed tools that never reach `execute`). They are declared as `mcp.call` / `mcp.result` with `server` = `ai-sdk:local`, as the SDK's `traceTool` and the other connectors do (LiteLLM, OpenAI Agents SDK, OpenCode: `<tool>:local`). Tools that come from an MCP client (`await mcpClient.tools()`, with the AI SDK's MCP client) can pass the server's name: `withUndenia(await mcpClient.tools(), { server: "billing-mcp" })`. A dedicated `tool.*` kind would need a SPEC change first; the shared `<tool>:local` convention is readable enough and is what every connector already writes, so no change is proposed here.

Provider-executed tools (OpenAI web search, Anthropic code execution...) have no `execute` and are returned unchanged; their calls and results appear in the response content and are covered by `llm.response.body_sha256`.

### Agent identity

The claimed agent, kept by the sensor or the gateway as `declared_agent_id`:

1. a call's `providerOptions.undenia.agentId` (model calls only: `generateText({ ..., providerOptions: { undenia: { agentId: "billing-bot" } } })`; providers ignore keys of other providers, and the option is part of the hashed call options);
2. the `agentId` option of `undeniaMiddleware` / `withUndenia` (the natural place: one wrapped model per agent);
3. the recorder's `defaultAgentId`, default `ai-sdk`.

Attribution stays the sensor's (sending process) or the gateway's (token). `experimental_telemetry.functionId` is not visible to a middleware (Phase 0); on the OpenTelemetry path the receiver uses it (`ai.telemetry.functionId`). One SDK client per agent id, at most `maxClients` (256) kept, least recently used closed first.

### Failure behaviour

- The model call and the tool always proceed. Every connector step (labels, hashing, `emit`, stream observation, client creation) is guarded; an error is counted in `stats.errors`, its class name is passed to the optional `onError`, and never raised. A throwing `onError` is ignored.
- The model's and the tool's own errors reach the application unchanged (the same object), after `llm.response` / `mcp.result` has been queued.
- Streams are passed through part by part (`highWaterMark: 0`, so back-pressure is the reader's); cancellation is forwarded to the model's stream with its reason.
- `emit` only enqueues (bounded queue, default 1000 events per agent; when full the newest event is dropped and counted). The number of events not delivered so far is chained in later events as `connector_dropped`, so a reader sees that the record has a hole.
- Sync tools stay sync: the wrapper returns what `execute` returns (a value, a promise, or a wrapped async iterable).
- Measured: with a gateway that answers after 2 s, 20 model calls take the same time as without the connector (test); end to end, the application runs as fast with the gateway down as up.

**Strict mode** (refuse the call when Undenia cannot record it) is not in this version: it needs a synchronous send (`Client.sendNow()`), which the TypeScript SDK gains in #108. It is a follow-up: `undeniaMiddleware({ strict: true })` would `sendNow` the `llm.request` and throw before calling the model when it is not accepted in time, and the same for `mcp.call`.

### OpenTelemetry path (no connector)

The AI SDK can export its own spans; `undenia-gateway` receives OTLP/HTTP on `POST /v1/otlp/traces` and maps model and tool spans to declared events (design 0002, `docs/.../guides/otel.md`). Nothing new is needed in the receiver: this design documents the setup for the AI SDK and tests it end to end.

| AI SDK | Setup | Spans mapped |
| --- | --- | --- |
| 7 | `telemetry: { functionId, integrations: [new LegacyOpenTelemetry({ tracer })] }` (`@ai-sdk/otel`) | `ai.generateText.doGenerate`, `ai.streamText.doStream`, `ai.toolCall` → `llm.*`, `mcp.*`; `ai.telemetry.functionId` → `declared_agent_id` |
| 7 | `integrations: [new OpenTelemetry({ tracer })]` | GenAI conventions: `chat`, `execute_tool` → `llm.*`, `mcp.*` |
| 5, 6 | `experimental_telemetry: { isEnabled: true, functionId }` with a registered tracer provider | `ai.*` spans as above |

Comparison, for the guide:

| | Middleware + tool wrapper | OpenTelemetry |
| --- | --- | --- |
| Code change | wrap the model and the tools | add an exporter and enable telemetry |
| Destination | local sensor or gateway | gateway only |
| Hashes | computed in the process; prompts never leave it | the AI SDK puts prompts and answers on the spans (`recordInputs` / `recordOutputs`, on by default): they travel to the gateway, which hashes them at reception and never stores them; set `recordInputs: false`, `recordOutputs: false` to keep them in the process (the hashes are then of empty content) |
| Streamed answers | hashed as assembled content | as recorded on the span |
| Tool ↔ model link | `tool_call_ids` | trace and span ids |
| Failure isolation | bounded queue, counted | the exporter's (bounded timeout, dropped spans) |
| Edge runtimes | `@undenia/ai-sdk/edge` | an OTLP exporter that works there |

Both can run together; events are then recorded twice, with different `via`.

### Packaging, CI, release

- `pnpm` (lock file committed), tsup (ESM + CJS + types), vitest with coverage thresholds (90 % lines, functions, statements; 85 % branches), eslint strict type-checked, `tsc` strict.
- CI `.github/workflows/integrations-vercel-ai.yml`: Node 22 and 24; ai 5.0.0, 6.x, locked, latest; end-to-end job (gateway, both verifiers plus the TypeScript one); weekly canary opening an issue labelled `connector: vercel-ai`.
- Release `.github/workflows/release-integration-vercel-ai.yml`: tag `integration-vercel-ai-v*`, npm trusted publishing (OIDC) with provenance, no long-lived token.

## Security considerations

- Declared, not observed: the events say what the application claims. The sensor or the gateway signs them, attributes them to the sending process or token, keeps the claimed agent apart, and can be compared with what they observe (the gateway's own `llm.*` events when the model's `baseURL` points at it, as in the end-to-end test).
- Only hashes of content leave the process; tested by a property test over random content (prompts, system prompts, tool descriptions, answers, reasoning, tool inputs, outputs, error messages), by the recorded fixtures, and by the end-to-end script on the exported journal (prompt, answer, tool input and output, error message, provider key, gateway token).
- Low-entropy content (a yes/no answer, a short tool input) can be guessed from its hash. This is inherent to `*_sha256` in SPEC §6 and the same for every connector.
- `providerOptions.undenia.agentId` is a claim like any other agent id.
- The edge `FetchTransport` relies on the platform's TLS; it refuses `http://`, credentials in the URL and redirects.

## Alternatives

- **Wrapping the provider** (`wrapProvider`) instead of a model: available as `wrapProvider({ provider, languageModelMiddleware: undenia.middleware() })` with the same middleware; no separate API needed.
- **`onStepFinish` / `onFinish` callbacks** of `generateText`: they see every step, but after the fact (no `llm.request` before the call), not for direct `model.doGenerate` users, and each call site must pass them. The middleware covers every call through the model.
- **Only the OpenTelemetry path**: no package to maintain, but prompts travel in the spans to the gateway (unless turned off, which also empties the hashes), no local sensor, and no edge support without an exporter. Kept as the documented zero-code option.
- **AI SDK 7 tracing channel** (`diagnostics_channel`): Node.js only, and the same span data; possible later.
- **Hashing the provider's raw HTTP bodies** (`result.request.body`, `response.body`): exact bytes, but not available for every provider or for streams, and optional in the specification. The gateway records the wire bytes when the model goes through it.

## Open questions

- Strict mode once `Client.sendNow()` lands (#108).
- Image, embedding, speech and transcription models have their own middleware types (`wrapImageModel`, `wrapEmbeddingModel`); they could be declared as `llm.*` too.
- Upstream: the AI SDK documentation lists observability integrations; a page or a pull request after the first release (Phase 4 of #67).
