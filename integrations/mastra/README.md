# @undenia/mastra

[![Tested with Mastra 1.0.0 to latest](https://img.shields.io/badge/tested%20with%20Mastra-1.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#mastra) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-mastra.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-mastra.yml?query=event%3Aschedule)

Undenia exporter for [Mastra](https://mastra.ai) AI tracing. It turns every model call and tool call of your Mastra agents and workflows into tamper-evident evidence: declared events that the local [Undenia](https://undenia.com) sensor or `undenia-gateway` chain and sign. Only SHA-256 hashes of prompts, responses, tool arguments and results leave your process.

```bash
npm install @undenia/mastra @mastra/observability
```

```ts
import { Mastra } from "@mastra/core";
import { Observability } from "@mastra/observability";
import { UndeniaExporter } from "@undenia/mastra";

export const mastra = new Mastra({
  agents: { weatherAgent },
  observability: new Observability({
    configs: { undenia: { serviceName: "my-app", exporters: [new UndeniaExporter()] } },
  }),
});
```

The exporter sends to `UNDENIA_ENDPOINT` (default: the local sensor's socket) with `UNDENIA_TOKEN` when the endpoint is a gateway (`https://…`). It can sit next to your other Mastra exporters. See [examples/quickstart.mjs](examples/quickstart.mjs) and the [guide](https://docs.undenia.com/en/guides/mastra/).

Mastra 1.0 or newer (`@mastra/core` and `@mastra/observability` 1.x), Node.js 22 or newer.

## What is recorded

| Mastra span | Undenia events |
| --- | --- |
| `model_inference` (one provider call; `model_step` on Mastra releases without it) | `llm.request` + `llm.response`: `provider`, `model`, `tokens_in`, `tokens_out`, `finish_reason`, `response_id`, `body_sha256` of the prompt and of the response |
| `tool_call` (Mastra tool) | `mcp.call` + `mcp.result`, `server: "mastra:local"`, `tool`, `args_sha256`, `result_sha256` |
| `mcp_tool_call` (`@mastra/mcp`) | the same, with `server` = the MCP server and `tool` = the MCP tool name |
| `provider_tool_call` (web search, code execution run by the provider) | the same, with `server: "mastra:provider"` |
| `workflow_run`, `workflow_step` | `workflow` and `step` on the events of the calls made inside them |

Every event also carries `trace_id`, `span_id`, `parent_span_id`, `started_at`, `ended_at` and `via: {"name": "mastra", "version": <@mastra/core version>}`. A failed call gets `error` (the error class name, never the message). A call whose content Mastra hid (`tracingOptions: { hideInput: true }`) gets `content_withheld: true`.

The claimed agent (`declared_agent_id`) is the Mastra agent's `id` (its `name` as display name), else the workflow's id, else `mastra`. The sensor or the gateway attribute the event to your process or to the gateway token.

## Options

| Option | Default | |
| --- | --- | --- |
| `endpoint` | `UNDENIA_ENDPOINT`, then the local sensor | `unix://…`, `pipe://…` or `https://…` |
| `token` | `UNDENIA_TOKEN` | gateway token |
| `agentFrom` | `["agent", "workflow"]` | where the agent id comes from, in order |
| `defaultAgentId` | `"mastra"` | agent id when nothing else matches |
| `maxClients` | 256 | SDK clients kept, one per agent |
| `onError` | none | called with a short message on each internal error |
| `clientOptions` | SDK defaults | `queueSize`, `batchSize`, `flushIntervalMs`, `maxRetries`, `timeoutMs` |

`exporter.stats` gives the counters (`spansRecorded`, `errors`, `sent`, `droppedQueueFull`…). `exporter.flush()` and `exporter.shutdown()` are called by Mastra; call them yourself in short-lived scripts.

## Failure behaviour

A failure of Undenia never breaks or slows Mastra: Mastra does not wait for exporters, every error inside the exporter is caught and counted, and events wait in a bounded queue sent in the background. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`). There is no strict mode: an exporter sees a call while or after it runs, so it cannot refuse it. Route the model calls through `undenia-gateway` to record what really left for the provider.

## Development

```bash
(cd ../../sdks/typescript && pnpm install && pnpm build)
pnpm install
pnpm check                      # typecheck, lint, tests with coverage, build
node test/support/capture.mjs   # re-record test/fixtures/spans-<mastra version>.json
node e2e/run.mjs --bin-dir ../../target/debug   # Mastra → undenia-gateway → verified export
```

The tests use a fake OpenAI-compatible provider on loopback and a local MCP server: no network, no API key. Design: [design/0019-mastra-connector.md](../../design/0019-mastra-connector.md).

## License

Apache-2.0
