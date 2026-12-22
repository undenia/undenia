# Undenia connector for LangChain.js and LangGraph.js

[![Tested with LangChain.js 1.0.0 to latest](https://img.shields.io/badge/tested%20with%20LangChain.js-1.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#langchain-and-langgraph) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-langchain.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-langchain.yml?query=event%3Aschedule)

`@undenia/langchain` records every chat model call and every tool call of your [LangChain.js](https://github.com/langchain-ai/langchainjs) chains and agents and your [LangGraph.js](https://github.com/langchain-ai/langgraphjs) graphs as [Undenia](https://undenia.com) evidence. It is a LangChain callback handler built on the [TypeScript SDK](../../../sdks/typescript/README.md) (`@undenia/sdk/node`). The Python package is [one directory up](../README.md); both follow the same design ([`design/0004-langchain-connector.md`](../../../design/0004-langchain-connector.md)) and hash the same conversation to the same values.

| LangChain.js run | Undenia events |
| --- | --- |
| chat model or LLM, streaming or not | `llm.request` (start) + `llm.response` (end) |
| tool | `mcp.call` + `mcp.result` |
| any of them failing | the same pair, the second carrying `error` (the error class) |

> Status: alpha, tracked in [#53](https://github.com/undenia/undenia/issues/53).

## Install

```bash
npm install @undenia/langchain @langchain/core
```

Node.js 20.19 or newer, `@langchain/core` 1.x (a peer dependency).

## Use it

```ts
import { UndeniaCallbackHandler, undeniaConfig } from "@undenia/langchain";

// One line in LangGraph.js: the process-wide handler and the agent id.
await graph.invoke(inputs, undeniaConfig("billing-agent"));

// Or pass a handler yourself, to any runnable.
const handler = new UndeniaCallbackHandler(); // UNDENIA_ENDPOINT, else the local sensor
await chain.invoke(inputs, { callbacks: [handler] });
await handler.flush();
```

`withMcpServer(tools, "filesystem")` marks tools (for example from `@langchain/mcp-adapters`) with their MCP server; other tools are recorded with `server` = `langchain:local`.

## Options

| Option | Environment (`defaultHandler()`) | Default |
| --- | --- | --- |
| `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| `token` | `UNDENIA_TOKEN` | none |
| `client` (an SDK `Client`: every event under its agent) | none | none |
| `agentFrom`: `metadata`, `graph`, `node`, `runName` | `UNDENIA_LANGCHAIN_AGENT_FROM` | `["metadata", "graph", "runName"]` |
| `defaultAgentId` | `UNDENIA_LANGCHAIN_DEFAULT_AGENT` | `langchain` |
| `strict`: declare each model and tool call before it starts, refuse it if Undenia does not accept | `UNDENIA_LANGCHAIN_STRICT` | `false` |
| `strictTimeoutMs` | none | `2000` |
| `maxClients`, `onError`, `clientOptions` (`queueSize`, `timeoutMs`…) | none | 256, none, SDK defaults |

Agent sources work as in the Python package: `metadata.undenia_agent_id` of the run, the innermost LangGraph graph name (not the default `LangGraph`), the node (opt-in), the run name.

## What leaves the process

Only hashes of messages, prompts, generations, tool arguments and results, plus provider, model, run ids, the model's tool call id, token counts, the LangGraph graph, node and step, a hash of the thread id, durations and, on failure, the error class. Tool arguments arrive as a JSON string in LangChain.js: a JSON object is hashed as the object, like the Python package does.

By default the handler never throws into LangChain and never waits on the network: events go to the SDK's bounded queue, errors are counted in `handler.stats`, and the number of events lost so far is chained as `connector_dropped`.

## Strict mode

```ts
const handler = new UndeniaCallbackHandler({ strict: true, strictTimeoutMs: 2000 });
```

Each `llm.request` and `mcp.call` is sent with the SDK's `Client.sendNow()` before the call starts and carries `declared_before_call: true`. If the sensor or the gateway does not accept it within `strictTimeoutMs`, or the handler itself fails, the handler throws `UndeniaUnavailableError` and the model call or the tool does not run: the handler sets LangChain's `raiseError` so that LangChain re-throws it (LangChain also logs it with `console.error`). Results (`llm.response`, `mcp.result`) still go through the queue. Same behaviour as the Python package's `strict=True`; counted in `handler.stats.strictDeclared` and `strictRefused`.

Not in this package (yet): a process-wide `enable()`.

## Development

The package uses the TypeScript SDK of this repository (a pnpm override), so build it first:

```bash
(cd ../../../sdks/typescript && pnpm install --frozen-lockfile && pnpm build)
pnpm install --frozen-lockfile
pnpm check   # typecheck, lint, tests with coverage, build
```

The tests use real `@langchain/core` and `@langchain/langgraph` with fake chat models, and check the hashes against the Python package's recorded fixtures (`../tests/fixtures/parity.json`). `../e2e/run.py --js` runs a LangGraph.js agent with `ChatOpenAI` through `undenia-gateway`.

## License

Apache-2.0. See [LICENSE](LICENSE).
