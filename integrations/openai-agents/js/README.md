# Undenia connector for the OpenAI Agents SDK (JavaScript)

[![Tested with OpenAI Agents SDK (JavaScript) 0.20.0 to latest](https://img.shields.io/badge/tested%20with%20OpenAI%20Agents%20SDK%20%28JavaScript%29-0.20.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#openai-agents-sdk) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-openai-agents.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-openai-agents.yml?query=event%3Aschedule)

`@undenia/openai-agents` is a tracing processor for the [OpenAI Agents SDK for JavaScript](https://github.com/openai/openai-agents-js) (`@openai/agents`). It records every model call, tool call, MCP call, handoff and guardrail of your agents as [Undenia](https://undenia.com) evidence, without changing your agents.

It maps spans exactly like the Python package: see the [connector README](../README.md) for the events, what leaves your process and the trust model, and [`design/0006-openai-agents-connector.md`](../../../design/0006-openai-agents-connector.md) for the details.

## Install

```bash
npm install @undenia/openai-agents
```

Node.js 22 or newer, `@openai/agents` 0.20 or newer (peer dependency `@openai/agents-core`).

## Use

```ts
import { addTraceProcessor } from "@openai/agents";
import { UndeniaTracingProcessor } from "@undenia/openai-agents";

addTraceProcessor(new UndeniaTracingProcessor());
// or, instead of the SDK's default exporter to the OpenAI dashboard:
// setTraceProcessors([new UndeniaTracingProcessor()]);
```

```bash
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
export UNDENIA_TOKEN=...                               # gateway token, gateway only
```

The Agents SDK turns tracing off when `NODE_ENV` is `test`, and in browsers. Call `setTracingDisabled(false)` if you want evidence from test runs.

## Options

| Option | Default |
| --- | --- |
| `endpoint` | `UNDENIA_ENDPOINT`, then the local sensor |
| `token` | `UNDENIA_TOKEN` |
| `agentFrom` | `["agent", "workflow"]`: the enclosing agent's name, then the workflow name |
| `defaultAgentId` | `openai-agents` |
| `guardrailApprovals` | `true`: a guardrail tripwire is also declared as `approval.decided` (`denied`) |
| `maxClients` | 256 (one SDK client per agent) |
| `onError` | none: called with a short message on each internal error |
| `clientOptions` | passed to each SDK client (`queueSize`, `maxRetries`, `timeoutMs`…) |

`processor.stats` gives the counters, `await processor.flush()` waits until every event is sent, `await processor.shutdown()` flushes and closes.

Every processor method catches its own errors and always resolves: the Agents SDK does not catch errors from processors, so a failure of Undenia must never surface in your process.

## Limits

Those of the Python package, plus: with `traceIncludeSensitiveData: false`, Responses API events carry no token counts (the JavaScript SDK records usage only in the response it then withholds).

No strict mode, like the Python package: the call data reaches a trace processor in `onSpanEnd`, after the call, and `onSpanStart` is neither awaited by the run nor able to refuse it (`Span.start()` in `@openai/agents-core` 0.25 fires it and only logs its errors), so a processor cannot block a model or tool call. `@undenia/sdk` now has `Client.sendNow()` for strict modes, and this package will use it if the Agents SDK gains a hook that can refuse a call; until then, put `undenia-gateway` on the model path to make sure no model call goes unrecorded.

## Development

```bash
(cd ../../../sdks/typescript && pnpm install && pnpm build)   # the SDK is linked from the repository
pnpm install
pnpm check            # typecheck, lint, tests with coverage, build
```

The tests run the real `@openai/agents` against a fake OpenAI provider on loopback, with real function tools and an MCP server over stdio. `CAPTURE=1 pnpm vitest run test/capture.test.ts` records the span fixtures again.

## License

Apache-2.0. See [LICENSE](LICENSE).
