# 0004 — LangChain / LangGraph connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #99 (parent user story #53)

## Summary

`langchain-undenia` (Python, module `langchain_undenia`) and `@undenia/langchain` (TypeScript) are LangChain callback handlers that turn every chat model, LLM and tool run of LangChain chains and agents and LangGraph graphs into Undenia **declared** events: `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6). They are built on the existing SDKs (`undenia.client.Client`, `@undenia/sdk/node`), which hash every body before it leaves the process. LangChain becomes a witness. It never signs anything.

## Motivation

LangChain and LangGraph are the most used agent frameworks (RFC #19). Teams that run graphs in production need to show afterwards which model calls and tool calls an agent made, when, for which graph and conversation, and with which inputs and outputs (by hash), without rewriting their graphs. LangChain's callback system reaches every model and tool run, whatever the provider and wherever the run sits in a graph, so one handler covers them all.

## Versions

Investigated and tested in December 2026:

| | Oldest supported (tested in CI) | Latest (locked) |
| --- | --- | --- |
| `langchain-core` | 1.0.0 | 1.9.6 |
| `langgraph` / `langgraph-prebuilt` | 1.0.0 / 1.0.0 | 1.3.5 / 1.2.0 |
| `langchain-mcp-adapters` (tests only) | 0.3.0 | 0.3.2 |
| `@langchain/core` | 1.0.0 | 1.5.6 |
| `@langchain/langgraph` (tests only) | 1.0.0 (with `@langchain/langgraph-checkpoint` 1.0.0) | 1.8.1 |

The 0.x lines are not supported: LangChain 1.0 (October 2025) changed the message and agent APIs, and the 0.3 line no longer gets fixes. Python ≥ 3.11 and Node.js ≥ 20.19, like the SDKs.

Differences between versions that the connector absorbs: recent `langchain-core` passes the model's tool call id to `on_tool_start` (`tool_call_id`, or `lc_tool_call_id` in the metadata under LangGraph's `ToolNode`), 1.0.0 does not; recent `@langchain/core` reports its version in the run metadata (`versions`) and passes `toolCallId`, 1.0.0 does neither. Missing values are left out of the events.

## Design

### Trust model

- The application, like any SDK caller, **declares**. Its events are chained and signed by the sensor or the gateway that receives them, and stay marked as declared. They are cross-checked with what the sensor or the gateway observes, never trusted on their own.
- Someone who controls the application can omit calls or invent declared events. They cannot change or remove events already chained.
- Teams that need evidence signed by construction send model traffic through `undenia-gateway`: the gateway records what really left for the provider, with its own key, and the connector adds which graph, node and tool asked for it. The connector records the provider's response id (`response_id`) so a reader can match a declared response with the gateway's `upstream_response_id`. The end-to-end test runs this set-up.

### Hooks

| Callback (Python / TypeScript) | Use |
| --- | --- |
| `on_chat_model_start` / `handleChatModelStart`, `on_llm_start` / `handleLLMStart` | `llm.request`, at once; the run is kept in a map `run_id → pending call` |
| `on_llm_new_token` / `handleLLMNewToken` | marks the pending call as streamed (nothing is hashed per token) |
| `on_llm_end` / `handleLLMEnd` | `llm.response`, paired with the request by `run_id` |
| `on_llm_error` / `handleLLMError` | `llm.response` with `error` |
| `on_tool_start` / `handleToolStart` | `mcp.call`, at once |
| `on_tool_end`, `on_tool_error` / `handleToolEnd`, `handleToolError` | `mcp.result` |
| `on_chain_start`, `on_chain_end`, `on_chain_error` / `handleChain*` | only to know the LangGraph graph and node of a run (below); nothing is emitted |

The request is declared when the run starts, not at the end like the LiteLLM connector: the callback gives the input at start, and a call that never ends (crash, cancelled task) still leaves its request in the chain. Both maps are bounded (10,000 pending calls, 20,000 chain runs; the oldest entry is dropped and counted as `pending_evicted`), so a run whose end LangChain never reports cannot grow memory without limit. An end without a start (evicted, or a handler added mid-run) is counted as `unmatched_ends` and emits nothing.

The Python handler sets `run_inline = True`: it is cheap and thread-safe, so LangChain calls it in the caller's thread or event loop rather than in an executor, which keeps the events in order. The TypeScript handler sets `awaitHandlers = true` for the same reason, and so that the events are queued before `invoke` resolves in short-lived scripts.

### Settled points of the story

- **Streaming.** The aggregated generation is hashed at `on_llm_end`; chunks are not hashed one by one. Verified: LangChain passes the merged `ChatGenerationChunk` to `on_llm_end` for `stream()`, `astream()` and LangGraph's `stream_mode="messages"`, in both languages. Because a message is hashed by its view (below), a streamed answer hashes exactly like the same answer from `invoke()` (tested). The response carries `stream: true`.
- **Nested runs.** One pair per model or tool run. `parent_run_id` is kept as `parent_id`, the run id is the pair's `request_id` / `call_id`. Chains, prompts and graph nodes produce no events of their own: they are not model or tool calls, and SPEC §6 has no kind for them.
- **Tool calls that are not MCP calls** (local functions, built-in tools) are declared as `mcp.call` / `mcp.result` with `server` = `langchain:local`, as the SDK's `trace_tool` does with a caller-chosen server. A dedicated `tool.*` kind would read better but needs a SPEC change first and the sensor and gateway accept only `llm.*`, `mcp.*` and `approval.*` from SDKs today. Raised under open questions.
- **MCP server name.** `langchain-mcp-adapters` 0.3.x does not record the server of a tool anywhere a callback can see it (it builds the tool's metadata from the MCP annotations and `_meta` only). The connector therefore reads `metadata["undenia_mcp_server"]` (also `mcp_server` and `mcp_server_name`, in case an adapter adds them), and provides `with_mcp_server(tools, name)` and `get_mcp_tools(client)`, which loads the tools of a `MultiServerMCPClient` server by server and marks each with its server. Tested against a real MCP server over stdio. TypeScript: `withMcpServer()`.

### Mapping

| `data` member | Source |
| --- | --- |
| `provider` | `metadata.ls_provider`, else the model class name (last element of the serialized id), else `unknown` |
| `model` | `metadata.ls_model_name`, else the invocation parameters' `model` / `model_name` / `model_id` (`modelName` in TS), else the class name |
| `request_id`, `call_id` | the LangChain run id |
| `call_type` | `chat` or `llm` |
| `body_sha256` (request) | hash of the request view: the list of message views of the run (LangChain starts one run per message list), or the prompt string of a text LLM |
| `body_sha256` (response) | hash of the response view: the generated message view, or the generated text; a list when there are several generations; empty bytes on error |
| `tokens_in`, `tokens_out` | sum of the generations' `usage_metadata` (`input_tokens`, `output_tokens`), else `llm_output.token_usage` / `usage` (`llmOutput.tokenUsage` in TS), else 0 |
| `response_id` | the generated message's id when the provider gave one (LangChain's own `lc_…` / `run-…` ids are skipped) |
| `stream` | `true` when tokens were streamed |
| `server` | as above, else `langchain:local` |
| `tool` | the tool name (`serialized.name`; LangChain.js passes it as the run name) |
| `tool_call_id` | the model's tool call id, when LangChain passes it |
| `args_sha256` | hash of the parsed tool input (`inputs` in Python; in TypeScript the input string parsed as JSON when it is an object, else the string) |
| `result_sha256` | hash of the tool output (a `ToolMessage` by its view); empty bytes on error |
| `tool_status` | `"error"` when the tool failed but LangChain turned the error into a `ToolMessage` (`handle_tool_error`) |
| `error` | the exception class name, never its message or traceback (they may quote user content) |
| `duration_ms` | on the end event |
| `parent_id` | the parent run id |
| `langgraph_graph`, `langgraph_node`, `langgraph_step` | see below; `langgraph_step` from the metadata |
| `thread_sha256` | hash of `metadata.thread_id` (the application may choose a user id or an email as thread id: never sent in clear) |
| `via` | `{"name": "langchain", "version": <langchain-core version>}`. Not `source`, which the sensor and the gateway reserve. |
| `declared_before_call`, `connector_dropped` | strict mode and loss reporting, below |

Nothing else is copied: not the tags, not the metadata as a whole, not the invocation parameters, not the serialized model (whose `repr` can hold keys).

**What is hashed.** A message is reduced to its *view*: `{"type", "content"}` plus `name`, `tool_calls` (each `{"name", "args", "id"}`) and `tool_call_id` when present; chunk types (`AIMessageChunk`…) are written as their message type (`ai`…). LangChain's message ids, response metadata and usage are left out, so the hash depends on what was said, not on bookkeeping that changes between `invoke` and `stream` or between runs. A string is hashed as its UTF-8 bytes, anything else as the RFC 8785 canonical JSON of its JSON form (SDK `content_sha256`). Both packages implement the same view; `tests/fixtures/parity.json`, computed by the Python package from payloads recorded from LangChain, is checked by the TypeScript tests, and the end-to-end test checks that a Python and a JavaScript agent asking the same question produce the same request hash.

### Agent identity

The sensor and the gateway attribute each declared event to the sending process (sensor) or to the agent of the gateway token (gateway), and keep the claimed agent as `data.declared_agent_id`. The claimed agent is chosen from an ordered list of sources, first non-empty wins:

| Source | Value |
| --- | --- |
| `metadata` | `metadata["undenia_agent_id"]` (name: `undenia_agent_name`). Set by `undenia_config("…")`, or by `config={"metadata": …}`; LangChain passes it down to every child run. |
| `graph` | the name of the innermost LangGraph graph above the run, unless it is LangGraph's default name `LangGraph` |
| `node` | the innermost LangGraph node (from the chain runs, else `metadata.langgraph_node`) |
| `run_name` | the run name of the model or tool run (`run_name=`, `.with_config()`) |

Default order: `metadata`, `graph`, `run_name`, then the configured default (`langchain`). `node` is opt-in: in a ReAct graph the agent would alternate between `agent` (model calls) and `tools` (tool calls), which reads as two agents. The graph and node are always recorded in `langgraph_graph` / `langgraph_node` anyway.

How the graph and node are found: LangGraph tags the run of each node `graph:step:<n>` (both languages). The handler keeps the chain runs it sees (`run_id → name, parent, is_node`); when a node run starts, its parent is marked as a graph. For a model or tool run, the handler walks up the parents (at most 64 levels) to the first node run: that run's name is the node, and its parent, if marked as a graph, names the graph. This gives the innermost graph, so a subgraph used as a node (a "researcher" agent inside a "supervisor" graph) names its own calls. In LangChain.js the compiled graph's serialized id (`CompiledStateGraph`) marks it as a graph too.

One SDK client is kept per agent id (at most 256, least recently used one flushed and closed in the background), as in the LiteLLM connector. A caller can instead pass one SDK `Client`: every event is then declared under that client's agent.

### Set-up helpers

- `undenia_config(agent_id, handler=…, config=…)` returns a `RunnableConfig` with the handler and the agent metadata, merged into an existing config with LangChain's `merge_configs` (callbacks kept). `undeniaConfig()` in TypeScript.
- `enable()` registers the handler with LangChain's configure hooks, so every run of the process gets it without any config. LangChain only calls `.get()` on the hook's variable; the connector registers a process-wide object rather than a `ContextVar`, because a `ContextVar` set in one thread is not seen by threads started later. A run that also gets the same handler in its config records each call once (LangChain de-duplicates by identity). Python only: LangChain.js has no equivalent hook that works across async contexts without a global.
- `default_handler()` / `handler_from_env()` build the handler from `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_LANGCHAIN_AGENT_FROM`, `UNDENIA_LANGCHAIN_DEFAULT_AGENT`, `UNDENIA_LANGCHAIN_STRICT`.

### Failure behaviour

Default mode is the SDK's: `emit` only enqueues; the queue is bounded; a full queue drops the newest event and counts it; nothing raised inside the handler reaches LangChain (every hook catches everything; errors go to `on_error` and the counters, and a broken `on_error` is ignored). The number of events the process could not send is chained in each following event as `connector_dropped`. Tests: a transport that hangs 2 s per batch does not slow 20 model calls and 20 tool calls past 1.5 s; a mapping function that raises leaves the call's result unchanged.

Strict mode (Python, `strict=True`): the start event is sent with `Client.send_now()` (one attempt, bounded by the client's transport timeout, no queue) and carries `declared_before_call: true`. If the transport does not accept it, or the connector fails, the handler raises `UndeniaUnavailableError`; it sets LangChain's `raise_error` so that LangChain re-raises it, and the model call or the tool never runs (tested, and in the end-to-end test against a dead endpoint). Waiting happens in the caller's thread or event loop, because the handler runs inline.

### Packaging

- PyPI `langchain-undenia` (the name LangChain's integration guide asks for: `langchain-<partner>`), module `langchain_undenia`, in `integrations/langchain/`, Apache-2.0. Runtime dependencies: `undenia`, `langchain-core>=1.0,<2`. LangGraph is not a dependency: the handler reads its metadata and tags, and `undenia_config()` returns a plain `RunnableConfig`.
- npm `@undenia/langchain`, in `integrations/langchain/js/`, Apache-2.0, dual ESM/CJS. Runtime dependency `@undenia/sdk`; peer dependency `@langchain/core >=1.0.0 <2.0.0`. In this repository a pnpm override links the TypeScript SDK next to it, so tests run against the SDK's source; the published package depends on `@undenia/sdk` from npm.
- Releases: one tag `integration-langchain-v<version>` publishes both packages (PyPI trusted publishing, npm trusted publishing with provenance); the workflow checks that the tag matches both package versions.

## Security considerations

- No new signer and no change to the format: the connector uses existing declared kinds. Only the sensor or the gateway sign.
- Confidentiality: messages, prompts, generations, tool arguments and results are hashed in the application process. Property tests (Hypothesis in Python, fast-check in TypeScript) assert that no system prompt, prompt, answer, tool argument, tool result or thread id appears in any emitted event, streaming or not; the end-to-end test checks the exported chain for the same strings and for the provider key and the gateway token.
- The thread id is hashed: applications often use a user id or an email.
- Hashes of short or guessable content can be brute-forced. This is true of every declared event; the documentation repeats it.
- Identity: `metadata.undenia_agent_id` is chosen by the application, like every declared field; the sensor or gateway attribution (process or token) is what a reader trusts.
- Supply chain: `langchain-core` is the only new runtime dependency (MIT). Lock files are hashed and audited; LangGraph, the MCP adapters and `langchain-openai` are development dependencies only.

**Strict mode in TypeScript (#108).** `@undenia/sdk` 0.2.0 has `Client.sendNow()`, the same contract as the Python `send_now()`, but asynchronous: it resolves when the sensor or the gateway accepted the event and rejects within its timeout otherwise. With `strict: true` (or `UNDENIA_LANGCHAIN_STRICT=true`), `handleChatModelStart`, `handleLLMStart` and `handleToolStart` return the `sendNow()` promise; LangChain.js awaits handlers (`awaitHandlers`) and, because the handler sets `raiseError`, re-throws `UndeniaUnavailableError` from `CallbackManager.handleToolStart` / `handleChatModelStart` before the model or the tool runs (verified in `@langchain/core` 1.x: `consumeCallback` re-throws when `raiseError` is set; LangChain also logs the error with `console.error`). The wait is bounded by `strictTimeoutMs` (default 2,000 ms), after which the request is aborted. Default mode is unchanged and synchronous. Tested with fake models and LangGraph.js graphs, and in `e2e/run.py --js` against `undenia-gateway` (accepted before the call; refused with a dead endpoint, and the call never reaches the provider).

## Alternatives

- **LangSmith / OpenTelemetry tracing.** LangChain can export traces (LangSmith, or OTel through `langsmith[otel]`), and an OTel receiver is on the roadmap. Traces carry prompts and outputs in clear by default, and give no strict mode. Kept for the generic receiver.
- **Wrapping chat models and tools** (a `ChatModel` subclass or decorator). Exact, but every model and tool of every graph must be wrapped; callbacks reach them all, including prebuilt agents.
- **LangGraph `stream_mode="debug"` / checkpoints.** Graph-level, not call-level: model calls inside a node are invisible.
- **A `tool.*` kind for local tools.** Clearer, but needs a SPEC change; see open questions.

## Validation

- Fixtures recorded from LangChain 1.9.6 by `tests/capture.py` (model call, streamed call, failed call, text LLM, tool call, tool call from a model, failed tool call; content replaced by markers, ids made stable), replayed through the handler, and shared with the TypeScript tests through `parity.json`.
- Integration tests against real `langchain-core` / `langgraph` (Python, lowest and latest) and `@langchain/core` / `@langchain/langgraph` (TypeScript, lowest and latest) with fake chat models, real tools, a ReAct graph with `ToolNode`, a subgraph, batches, async and concurrent runs, `stream_mode="messages"`, and a real MCP server over stdio through `langchain-mcp-adapters`.
- `integrations/langchain/e2e/run.py`: a LangGraph agent using `ChatOpenAI` pointed at `undenia-gateway` in front of a fake OpenAI provider, with the connector declaring to the same gateway over TLS; a tool-using graph, a streamed graph, a failing model call and a strict refusal; with `--js`, the same with a LangGraph.js agent. The export verifies as intact with `undenia-verify` and `undenia-verify-py`, holds the gateway's observed events and the declared pairs attributed to the application's gateway token with the graph as `declared_agent_id`, and no prompt, answer, tool argument, result, thread id, provider key or token.

## Open questions

- Should local tools get a dedicated `tool.call` / `tool.result` kind (SPEC change, sensor and gateway allow-lists)?
- Should `langchain-mcp-adapters` record the server name in the tool metadata upstream, so that `get_mcp_tools()` becomes unnecessary? A pull request there would be small.
- Should retriever runs (RAG queries and documents) be recorded? There is no SPEC kind for them today.
