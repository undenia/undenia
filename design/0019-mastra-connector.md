# 0019 — Mastra connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #68 (connector roadmap, RFC #19)

## Summary

`@undenia/mastra` is an observability exporter for [Mastra](https://github.com/mastra-ai/mastra), the TypeScript agent framework. Added to the `exporters` of Mastra's `Observability` configuration, it turns every finished model call and tool call of Mastra agents and workflows into Undenia **declared** events (`llm.request` / `llm.response`, `mcp.call` / `mcp.result`, SPEC §6). The workflow and the workflow step a call ran in ride along as extra members. The events go to the local sensor or to `undenia-gateway` through the TypeScript SDK client, which hashes every body before it leaves the process. The connector never signs anything.

## Motivation

Mastra is one of the fastest-growing TypeScript agent frameworks, and its AI tracing has a public exporter interface used by every observability vendor (Langfuse, Braintrust, LangSmith, Datadog…). One exporter records what every agent and workflow of an application did (which agent called which model, which tool, inside which workflow step) without changing the agents' code. It is a P2 connector of RFC #19.

## Design

### Versions

| | Lowest supported | Latest tested when written |
| --- | --- | --- |
| `@mastra/core` | 1.0.0 (January 2026) | 1.91.0 |
| `@mastra/observability` | 1.0.0 | 1.25.3 |
| `@mastra/mcp` (MCP tools, optional) | 2.13.2 (needs `@mastra/core` ≥ 1.83) | 2.13.2 |

Node.js 22 or newer. The 0.x releases (AI tracing in `@mastra/core/ai-tracing`, a different exporter interface) are not supported: Mastra 1.0 is the first stable release and moved observability to `@mastra/observability`. CI runs the lowest, the locked and the latest versions, and the latest every week (an issue is opened when the weekly run fails).

### Extension point (settles "exporter interface stability")

`ObservabilityExporter` from `@mastra/core/observability`, checked in 1.0.0 and 1.91.0:

| Member | 1.0.0 | 1.91.0 | Use |
| --- | --- | --- | --- |
| `name` | yes | yes | `"undenia"` |
| `exportTracingEvent(event)` | called for every event | fallback when `onTracingEvent` is absent | delegates to `onTracingEvent` |
| `onTracingEvent(event)` | absent | preferred by the observability bus | handles the event synchronously |
| `flush()`, `shutdown()` | yes | yes | flush / flush and close the SDK clients |
| `init()`, `__setLogger()` | optional | optional | `init` does nothing; no logger is used |

A `TracingEvent` is `{ type: "span_started" | "span_updated" | "span_ended", exportedSpan }`. The exported span's members the connector reads (`id`, `traceId`, `parentSpanId`, `type`, `name`, `entityType`/`entityId`/`entityName`, `startTime`/`endTime`, `attributes`, `input`, `output`, `errorInfo`) are present and have the same meaning in both releases. Differences seen between them, all handled:

- `model_inference` spans (one per provider call, below `model_step`) exist only in recent releases; 1.0.0 has `model_step` only.
- In 1.0.0, model and tool spans carry the agent's internal workflow as their entity (`entityType: "workflow_step"`, `entityId: "stream-text-step"`), and `model_step` has no `model`, `provider` or `streaming` attribute. The agent is therefore found by walking up to the enclosing `agent_run` span, and the model by the enclosing `model_generation` span.
- In 1.0.0 a failed model call is marked by `finishReason: "error"` on the step, not by `errorInfo`.
- Recent releases add `parentEntity*` / `rootEntity*` members; they are used only as a fallback when the agent run's start was not seen.

The connector imports nothing from Mastra at run time: it implements the interface structurally (its own `MastraSpan` and `MastraTracingEvent` types), and the tests check with `tsc` that it is assignable to Mastra's `ObservabilityExporter` type. The interface is the one all Mastra's vendor exporters implement, so it is the most stable surface Mastra offers; the weekly canary catches changes.

How Mastra calls exporters matters for failure isolation and was verified in the source of both releases: in 1.0.0, `span.end()` calls `exportTracingEvent(...)` and attaches a `.catch` without awaiting it; in 1.91.0 the observability bus routes each event to `onTracingEvent` inside a `try`/`catch`, catches rejected promises, and keeps them only so that `flush()` can wait for them. In neither release does the agent wait for an exporter.

### Mapping

| Mastra span (`type`) | Undenia kinds | Members |
| --- | --- | --- |
| `model_inference` (one provider call) | `llm.request` + `llm.response` | `api: "mastra"`, `provider`, `model`, `request_id` = span id, `response_id`, `response_model` (when it differs), `step_index`, `streaming`, `finish_reason`, `api_host` (from `serverAddress`/`serverPort` when present), `body_sha256` of `input` (request) and `output` (response), `tokens_in`/`tokens_out` from `usage.inputTokens`/`outputTokens` |
| `model_step` (one step of a generation) | same | used when the step had no `model_inference` child (Mastra 1.0, or inference spans filtered out); skipped otherwise so each provider call is declared once |
| `tool_call` | `mcp.call` + `mcp.result` | `server: "mastra:local"`, `tool` = the tool's name as the agent exposes it, `call_id` = span id, `tool_call_id` (the model's id of the call), `args_sha256` of `input`, `result_sha256` of `output` |
| `mcp_tool_call` | `mcp.call` + `mcp.result` | `server` = `attributes.mcpServer`, `server_version`, `tool` = the MCP tool name (Mastra's `<server>_` prefix removed), as above otherwise |
| `provider_tool_call` (web search, code execution run by the provider) | `mcp.call` + `mcp.result` | `server: "mastra:provider"`, as above |
| `agent_run`, `model_generation`, `workflow_run`, `workflow_step` | none | name the agent, the model, the workflow and the step of the calls below them |
| chunks, processors, memory, workspace, RAG, scorer, generic, client tool spans… | none | counted as `spansIgnored` |

Why one pair per provider call and not one per `model_generation`: a generation is a whole `agent.generate()` (several model calls with tool calls between them, retries included); the gateway records one exchange per HTTP call, and SPEC §6's `llm.*` events describe one request and its response. A failed call retried by Mastra gives one failed pair per attempt.

Members on every event: `trace_id`, `span_id`, `parent_span_id`, `started_at`, `ended_at` (SPEC §3 format, from the span), `workflow` and `step` (the ids of the enclosing workflow run and workflow step, when the call ran inside a workflow), and `via: {"name": "mastra", "version": <@mastra/core version>}`. Never `source`: the sensor and the gateway reserve that member.

Hashes: a string is hashed as its UTF-8 bytes, anything else as the JCS of its JSON form (dates as ISO strings, binary data as its own hash). Mastra's span `input` for a model call is its own representation of the prompt (a message list where earlier tool calls are summarised), not the HTTP body, so `body_sha256` will not equal the gateway's hash of the bytes it forwarded; it identifies the content Mastra recorded. Teams that need the exact bytes also put the gateway on the model path (the end-to-end test does both).

Errors: when the span has `errorInfo`, `finishReason: "error"` or `success: false`, the second event gets `error`, whose value is the error class name (`AI_APICallError`, `TypeError`…) when it looks like an identifier, else `"error"`, plus `error_id`, `error_domain`, `error_category` when Mastra's own identifiers are there (`TOOL_EXECUTION_FAILED`, `TOOL`). The message is never copied: Mastra copies the thrown error's message, and a tool's message may quote its arguments. The response or result of a failed call is hashed as empty bytes and `tokens_out` is 0.

Nothing else from the span is copied. In particular never `metadata` (in 1.0.0 it holds the provider's raw response body), `requestContext`, the agent's instructions or prompt attributes, tool definitions, model parameters, provider options, the conversation id, tags, or error messages, stacks and details.

### Settled points of the story

**Exporter interface stability.** See "Extension point" above: same interface and same span members from 1.0.0 to 1.91.0, differences handled, no run-time import of Mastra, weekly canary on the latest release.

**Tool calls that are not MCP calls.** Local Mastra tools (`createTool`) are declared as `mcp.call` / `mcp.result` with `server: "mastra:local"`, as the SDK's `traceTool` helper and the other connectors do; tools the provider runs use `mastra:provider`. MCP tools (through `@mastra/mcp`'s `MCPClient`) keep their server name. A dedicated `tool.*` kind would need a SPEC change first; raised below.

**Withheld content.** `tracingOptions: { hideInput: true, hideOutput: true }` (per call) makes Mastra leave `input`/`output` off the spans before exporters see them. The connector hashes what is there; when the request side is absent it adds `content_withheld: true` to both events of the pair and uses the hash of empty bytes. A response that is absent while the request is present (and no error is recorded) gets `response_missing: true` (`result_missing: true` for tools). Span output processors configured in Mastra (such as `SensitiveDataFilter`) run before exporters too: the hashes are then of the filtered content.

**Strict mode.** None, and none possible with this extension point: exporters receive spans after the call they describe has started or finished, and Mastra never waits for an exporter, so an exporter cannot refuse a call. `Client.sendNow()` (PR #126) would not change that. A strict mode for Mastra would need another hook (an input processor for model calls, a tool wrapper for tools); it is left as an open question. The default mode is the SDK's, described below.

### Agent identity

The sensor and the gateway attribute each declared event to the sending process (sensor) or to the agent of the gateway token (gateway), and keep the claimed agent id as `data.declared_agent_id`. The connector claims, in order (`agentFrom`, default `["agent", "workflow"]`): the id of the closest enclosing agent run (the Mastra agent's `id`, its `name` as the agent name), then the id of the enclosing workflow run, then `defaultAgentId` (`mastra`). An agent called inside a workflow step is the agent; a tool called directly by a workflow step is attributed to the workflow. Values are cut to 256 bytes (id) and 1,024 bytes (name). One SDK client is kept per agent id, at most 256 (`maxClients`); the least recently used one is flushed and closed in the background.

### Failure behaviour

The default and only mode is the SDK's: `emit` enqueues; the queue is bounded; a full queue drops the newest event and counts it; nothing raised inside the connector reaches Mastra (errors go to `onError` and to the counters, a throwing `onError` is ignored, a malformed event is counted as an error). The number of events the process could not send is chained in each following event as `connector_dropped`.

`onTracingEvent` and `exportTracingEvent` never throw and never wait for the network: mapping, hashing and enqueueing happen synchronously when the span ends (the span's objects may be reused by Mastra afterwards), and delivery happens in the SDK's background flush. Measured on a shared 2-vCPU container: about 0.1 ms per call span at the median (0.75 ms at p95). Memory is bounded: at most 100,000 open spans are remembered (oldest dropped first), each as its parent link and labels only, never its content, and a span is forgotten when it ends.

Short-lived scripts and serverless functions should call `mastra.shutdown()`, `exporter.shutdown()` or `exporter.flush()` before exiting, as for any Mastra exporter.

### Packaging

- npm package `@undenia/mastra` in `integrations/mastra/`, Apache-2.0, ESM and CommonJS, types included. Depends on `@undenia/sdk`; peer dependency `@mastra/core >=1.0.0 <2`. Users also install `@mastra/observability` (they already do to configure tracing).
- Release workflow `release-integration-mastra.yml`, tag `integration-mastra-v*`, npm trusted publishing with provenance (OIDC, no long-lived token). The build job tests, builds, packs against the released `@undenia/sdk` and smoke-tests the tarball; the publish job only publishes that tarball.

### The OpenTelemetry path (fallback)

Mastra also has an OpenTelemetry exporter (`@mastra/otel-exporter`, GenAI semantic conventions). It can send to the OTLP receiver of `undenia-gateway` (#51, design 0002), which maps GenAI spans to declared events. That path needs no Undenia package in the application, but the OTel spans carry prompts and responses in clear until the receiver hashes them (on the wire to the gateway and in any collector between), and Mastra-specific members (workflow, step, MCP server) are lost or renamed. The documentation describes it as a fallback; the native exporter is recommended.

## Security considerations

- No new signer and no format change: existing declared kinds only. Only the sensor or the gateway sign.
- Confidentiality: prompts, messages, responses, tool arguments and results, MCP results are hashed in the agent's process. A property test (fast-check) replaces every piece of content of the recorded spans (inputs, outputs, error messages, stacks, metadata, request context, instructions) by generated strings and asserts that none appears in any emitted event; integration tests and the end-to-end test assert that markers placed in the prompt, the instructions, the arguments, the results, the error message, the workflow input, the provider key and the gateway token never appear.
- Error messages are never copied, only identifier-like class names and Mastra error ids.
- Hashes of short or guessable content can be brute-forced; this is true of every declared event and is repeated in the documentation.
- Identity: agent and workflow ids are chosen by the application, so they are claims (`declared_agent_id`). The gateway token or the process is the attribution.
- The connector reads span data only: no network call of its own except to Undenia, no monkey-patching, no run-time import of Mastra.
- Supply chain: dependencies pinned in `pnpm-lock.yaml`; Mastra is a peer and development dependency only. `@mastra/core` depends on `json-schema` 0.4.0, whose license GitHub reads as `AFL-2.1 AND AFL-3.0 AND BSD-3-Clause` (outside the allowed list), but imports it only for types, from its `.d.ts` files. A pnpm override replaces it in the lock by `@types/json-schema` (MIT), which declares the same types; the tests and the type check run with it.

## Alternatives

- **OpenTelemetry exporter to the gateway's OTLP receiver**: see above; kept as the documented fallback.
- **Wrapping the model (`wrapLanguageModel` / a custom model)**: sees prompts and answers, but not tools, MCP calls or workflow steps, and requires changing every agent.
- **Only the gateway**: records what leaves for the provider, signed by construction, but does not know which agent asked, which tool ran locally or which workflow step was running. Both together give the full picture; the guide recommends it.

## Validation

`integrations/mastra/e2e/run.mjs` runs on loopback: a fake OpenAI provider, `undenia-gateway` in front of it, a Mastra application (`e2e/app.mjs`, the built package) whose models point at the gateway's `/openai/v1` route with a gateway token, and the exporter declaring to the same gateway with the same token. Scenarios: a generated run with a tool call, a streamed run, a failing tool, a failing model, a workflow whose step calls the agent, a run with hidden input and output, and an agent with the tools of a local MCP server. The export verifies as intact with `undenia-verify`, `undenia-verify-py` and `undenia-verify-js`; it holds the gateway's observed `llm.*` events and the connector's declared events, attributed to the token's agent, with the Mastra agent ids as `declared_agent_id`, one pair per model call and per tool call, the workflow and step, the failure labels, `content_withheld`, and the MCP server; no prompt, answer, argument, result, key or token appears in it.

Unit tests replay events recorded from Mastra 1.0.0 and 1.91.0 (`test/fixtures/spans-<version>.json`, regenerated by `node test/support/capture.mjs`; the content is the scenarios' markers, chunk and processor spans and tool schemas are left out to keep the files small). Integration tests run the real Mastra with the fake provider, real tools, a real workflow and a real MCP server over stdio (Mastra ≥ 1.83), and check that an unreachable sensor, a broken connector and a transport that never answers neither break nor slow the agent.

## Open questions

- A dedicated declared kind for non-MCP tools (`tool.call` / `tool.result`)? It needs a SPEC §6 change and the sensor and the gateway to accept it from SDKs.
- A strict mode for Mastra (refuse a call that could not be recorded) through an input processor and a tool wrapper, once `Client.sendNow()` (#126) is released?
- Should `client_tool_call` spans (tools that run in a browser client) be declared? Their result is not on the span, so only the call could be.
