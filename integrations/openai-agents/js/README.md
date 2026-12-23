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
| `strict` | `UNDENIA_OPENAI_AGENTS_STRICT` (`true`, `1`, `yes`, `on`), else `false`: see [Strict mode](#strict-mode) |
| `strictTimeoutMs` | `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` (in seconds), else 2,000 ms; at most 60,000 |

`processor.stats` gives the counters, `await processor.flush()` waits until every event is sent, `await processor.shutdown()` flushes and closes.

Every processor method catches its own errors and always resolves: the Agents SDK does not catch errors from processors, so a failure of Undenia must never surface in your process.

## Strict mode

Strict mode refuses a model call or a tool call when Undenia cannot record it, instead of letting it run without evidence. Turn it on with `UNDENIA_OPENAI_AGENTS_STRICT=true` (or `strict: true`) and wrap your agents' models:

```ts
import { Agent, OpenAIProvider, Runner, setTraceProcessors } from "@openai/agents";
import { UndeniaStrictModeError, UndeniaTracingProcessor } from "@undenia/openai-agents";

const processor = new UndeniaTracingProcessor(); // strict when UNDENIA_OPENAI_AGENTS_STRICT=true
setTraceProcessors([processor]);

// Agents whose model is a name: wrap the run's model provider.
const runner = new Runner({ modelProvider: processor.modelProvider(new OpenAIProvider()) });
// Agents whose model is a Model object: wrap the model.
const agent = new Agent({ name: "Analyst", model: processor.wrapModel(myModel), tools: [lookup] });

try {
  await runner.run(agent, "...");
} catch (e) {
  if (e instanceof UndeniaStrictModeError) {
    // Undenia could not record a call: it did not run.
  }
}
```

Before each model request, the wrapper declares it to Undenia with `Client.sendNow()` and waits until it is accepted, for at most `strictTimeoutMs`. When the model answers, it declares every tool call the answer asks for (function tools, MCP tools, computer, shell, apply patch) before the runner sees the answer. If Undenia does not accept a declaration, the run stops with `UndeniaStrictModeError`: the request is never sent, or the runner never sees the tool calls and runs none of them. Each call is still recorded once: the request before the call, the response when its span ends. Without strict mode the wrappers only pass calls on, so you can always wrap and switch strict mode with the environment.

Why a model wrapper and not run hooks, as in Python: the JavaScript SDK emits its run and agent hooks (`agent_start`, `agent_tool_start`…) as events and does not await their listeners, so a listener cannot hold or refuse a call (verified with `@openai/agents` 0.20.0 and 0.25.0: the tool runs and the listener's rejection goes unhandled). The model is the one awaited step that sees both every model request and every tool call before it runs.

Things to know:

- Wrap every model: a model object that is not wrapped is not gated. The processor counts the calls that ended without a declaration in `stats.strictUnmatched` and reports the first one through `onError`, so a missing wrapper shows up in tests.
- Agents used as tools inherit the run's model provider; give them a wrapped model if their model is an object.
- `wrapModel(model, "gpt-4.1")` names the model in the declaration when the model object keeps its name private (the Chat Completions model does).
- MCP tool calls are declared with their server's label once the processor has seen the server's tool listing (it is traced before the first model call of a run); otherwise, and for tools whose names the SDK prefixes with the server name, they are declared on `openai-agents:local` and the result carries the real label.
- A tool call refused because Undenia did not accept one declaration stops the whole turn: none of the turn's tool calls run. A declaration that reaches Undenia after the timeout leaves a request whose call was refused.

## Limits

Those of the Python package, plus: with `traceIncludeSensitiveData: false`, Responses API events carry no token counts (the JavaScript SDK records usage only in the response it then withholds).

## Development

```bash
(cd ../../../sdks/typescript && pnpm install && pnpm build)   # the SDK is linked from the repository
pnpm install
pnpm check            # typecheck, lint, tests with coverage, build
```

The tests run the real `@openai/agents` against a fake OpenAI provider on loopback, with real function tools and an MCP server over stdio. `CAPTURE=1 pnpm vitest run test/capture.test.ts` records the span fixtures again.

## License

Apache-2.0. See [LICENSE](LICENSE).
