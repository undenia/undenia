# 0014 — LlamaIndex connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: pull request to come (user story #62)

## Summary

`llama-index-instrumentation-undenia` (Python, module `undenia_llamaindex`) is an event handler and a span handler for LlamaIndex's instrumentation module. Attached to the root dispatcher, it turns every LLM call (chat and completion, streamed or not) and every tool call of LlamaIndex agents, workflows, query engines and direct calls into Undenia **declared** events: `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6). It is built on the Python SDK (`undenia.client.Client`), which hashes every body before it leaves the process. LlamaIndex becomes a witness. It never signs anything.

## Motivation

LlamaIndex is the framework of choice for document agents (RAG over contracts, filings, policies) in finance and legal teams, where what the agent read and answered must be provable afterwards (RFC #19). LlamaIndex already reports what it does through its instrumentation module: every LLM integration emits the same events, and every tool, LLM method and workflow step runs in a dispatcher span. One handler on the root dispatcher therefore reaches every model and tool call of the process, whatever the provider and whatever the agent type, with one line of set-up.

## Versions

Investigated and tested in December 2026:

| | Oldest supported (tested in CI) | Latest (tested in CI) |
| --- | --- | --- |
| `llama-index-core` | 0.13.0 (July 2025) | 0.14.26 |
| `llama-index-workflows` (pulled by core) | 1.3.0 | 2.26.1 |
| `llama-index-instrumentation` (pulled by core) | 0.6.0 | 0.6.0 |
| `llama-index-llms-openai` (fixtures and end-to-end only) | | 0.9.1 |

0.12 and older are not supported: they still carry the agents removed in 0.13 (`AgentRunner`, `OpenAIAgent`...), whose tool events differ, and `llama_index.core.agent.workflow` only became the agent API in the 0.12 line. 0.13 is where the workflow agents (`FunctionAgent`, `ReActAgent`, `AgentWorkflow`) are the only agents. Python ≥ 3.11, like the SDK.

Differences between versions that the connector absorbs (all tested, both ends of the range in CI):

- `llama-index-workflows` 2 calls workflow steps unbound (the span has no instance); version 1 binds them to the workflow. The connector reads the step's input event in both cases.
- Version 2 tags every event and span of a run with a random `llamaindex.run_id`; version 1 does not. It is copied when present.
- 0.14 keeps each tool call of a message twice, as a `ToolCallBlock` and in `additional_kwargs["tool_calls"]`; 0.13 only in `additional_kwargs`. The message view counts each tool call once.
- `model_dict` is `to_payload()` in 0.14 (class name and `LLMMetadata`, no credentials) and `to_dict()` minus `api_key` in 0.13 (which still holds the API base and the headers). The connector reads only the model name and the class name from it.
- 0.13's agents stream from the LLM even with `streaming=False`. Nothing to do: streamed calls are paired like the others.

## Design

### Trust model

- The application, like any SDK caller, **declares**. Its events are chained and signed by the sensor or the gateway that receives them, and stay marked as declared. They are cross-checked with what the sensor or the gateway observes, never trusted on their own.
- Someone who controls the application can omit calls or invent declared events. They cannot change or remove events already chained.
- Teams that need evidence signed by construction send model traffic through `undenia-gateway` (LlamaIndex LLMs take an `api_base`): the gateway records what really left for the provider, with its own key, and the connector adds which agent and workflow asked and which tools ran. The connector records the provider's response id (`response_id`) so a reader can match a declared response with the gateway's `upstream_response_id`. The end-to-end test runs this set-up.
- The connector writes `via: {"name": "llamaindex", "version": <llama-index-core version>}`, never `source`.

### Settled points of the story

- **Exact event names in the supported range.** The instrumentation events the connector uses are, in both 0.13.0 and 0.14.26: `LLMChatStartEvent`, `LLMChatInProgressEvent`, `LLMChatEndEvent`, `LLMCompletionStartEvent`, `LLMCompletionInProgressEvent`, `LLMCompletionEndEvent` (emitted by the `llm_chat_callback` / `llm_completion_callback` decorators every LLM integration uses) and `ExceptionEvent` (emitted only when a stream fails after it started). The events are matched by `class_name()`, so the connector imports none of them. Verified by reading `llama_index/core/llms/callbacks.py` and by the recorded fixtures.
  - `AgentToolCallEvent` (named in the story) is still **defined** but **never emitted** in the supported range: it belonged to the agents removed in 0.13 (grep of 0.13.0 and 0.14.26). Tool calls are read from **spans** instead: `BaseTool` is a `DispatcherSpanMixin`, so `BaseTool.__call__` and `AsyncBaseTool.call` / `acall` (every `FunctionTool`, `QueryEngineTool`, MCP tool, handoff tool) run in a span whose instance is the tool, whose bound arguments are the tool arguments and whose result is the `ToolOutput`. A tool that raises drops its span with the exception.
  - A failed non-streamed LLM call emits no end event: its span is dropped (`span_drop` with the exception). `SpanDropEvent` is not used: its only payload is `str(exception)`, which may quote user content.
- **In-tree package or external?** External for now: `integrations/llamaindex/` in this repository, published to PyPI as `llama-index-instrumentation-undenia` (the name the story gives; LlamaIndex's own observability packages are named `llama-index-callbacks-*`), module `undenia_llamaindex`. Reasons: it is released and tested with the SDK and the gateway it talks to (the end-to-end test needs `undenia-gateway`), and it needs no change in LlamaIndex. Moving it to `llama-index-integrations/` later is possible without code changes (it only uses the public `BaseEventHandler` / `BaseSpanHandler` API); phase 4 asks the maintainers which they prefer, and the package would take the name they choose there.
- **Tool calls that are not MCP calls** (local functions, query engine tools, handoffs) are declared as `mcp.call` / `mcp.result` with `server` = `llamaindex:local`, as the SDK's `trace_tool` does with a caller-chosen server. A dedicated `tool.*` kind would read better but needs a SPEC change first, and the sensor and gateway accept only `llm.*`, `mcp.*` and `approval.*` from SDKs today. Raised under open questions. Tools loaded from an MCP server (`llama-index-tools-mcp`) carry no server name a span can see: `with_mcp_server(tools, name)` marks them, and they are declared with that server.

### Hooks

| LlamaIndex signal | Use |
| --- | --- |
| `LLMChatStartEvent`, `LLMCompletionStartEvent` | `llm.request`, at once; the call is kept in a map `span id → pending call` |
| `LLM*InProgressEvent` | marks the pending call as streamed (nothing is hashed per chunk) |
| `LLMChatEndEvent`, `LLMCompletionEndEvent` | `llm.response`, paired with the request by the event's span id |
| `ExceptionEvent` (stream failed), dropped LLM span (call failed) | `llm.response` with `error` |
| tool span entered (`BaseTool.__call__` / `call` / `acall`) | `mcp.call` |
| tool span exited / dropped | `mcp.result` (with `tool_status: "error"` for `ToolOutput(is_error=True)`), or with `error` |
| every other span | remembered (parent, and what it says about the agent); nothing emitted |

LLM calls are paired by **events**, not by their span: a streamed call's span exits when the generator is returned, before the stream is read, while the end event carries the same span id when the stream ends. The request is declared at start, so a call that never ends (a crash, a stream never read) still leaves its request in the chain.

Spans are kept in a bounded map (50,000 open spans; LlamaIndex opens many: every `TransformComponent`, LLM method and workflow step), pending calls in another (10,000). The oldest entry is dropped and counted (`spans_evicted`, `pending_evicted`), so a call whose end LlamaIndex never reports cannot grow memory without limit. An end without a start (evicted, or a recorder attached mid-call) is counted as `unmatched_ends` and emits nothing.

**One call, one pair.** Many LLM classes call themselves: `CustomLLM.achat` calls `chat`, which calls `complete`; `astream_chat` returns a generator that calls `stream_chat`. Each of these methods is decorated, so LlamaIndex emits a start event for each. The connector declares only the outermost:

- a start event whose span has an ancestor span of the same LLM object with a pending (or skipped) call is skipped (span nesting: `achat` → `chat` → `complete`);
- a start event on the same LLM object with the same message objects (identity of the last message, or of the prompt) as a pending call is skipped. This catches `astream_chat` → `stream_chat`, where the inner call starts from the generator, after the outer span has exited, so span nesting cannot see it. Concurrent calls on one LLM object with different messages are all declared (tested).

The same rule applies to tools: a tool span inside a pending call of the same tool, or of the adapter that wraps it (`BaseToolAsyncAdapter.base_tool`), is skipped. Two different LLMs nested (a router asking another model) are both declared, the inner one with the outer one as `parent_id`.

### Mapping

| `data` member | Source |
| --- | --- |
| `provider` | the LlamaIndex integration package of the LLM class (`llama_index.llms.openai.base` → `openai`), else the class name, else `model_dict.class_name`, else `unknown` |
| `model` | `model_dict.model`, else `model_name` (from `LLMMetadata`), `model_id`, `deployment_name`, `engine`, else `unknown` |
| `request_id` | the LLM span id (`OpenAI.achat-<uuid>`); the start event id when there is no span |
| `call_type` | `chat` or `completion` |
| `body_sha256` (request) | hash of the list of message views, or of the prompt string |
| `body_sha256` (response) | hash of the answer's message view, or of the completion text; empty bytes on error |
| `tokens_in`, `tokens_out` | `response.raw.usage` (`prompt_tokens` / `completion_tokens`, or `input_tokens` / `output_tokens`), else `response.additional_kwargs`, else 0 |
| `response_id` | `response.raw.id`, when the provider gave one |
| `stream` | `true` when in-progress events were seen |
| `server` | `llamaindex:local`, or the name set by `with_mcp_server()` |
| `tool` | `tool.metadata.name` |
| `call_id` | the tool span id |
| `tool_call_id` | the model's tool call id: `ToolCall.tool_id` of the agent's `call_tool` step above the tool span |
| `args_sha256` | hash of the tool's keyword arguments (`{"args": [...], "kwargs": {...}}` when there are positional ones); the workflow `Context` a tool may receive (`ctx_param_name`) is left out |
| `result_sha256` | hash of `ToolOutput.content` (what the model sees); empty bytes on error |
| `tool_status` | `"error"` when the tool returned `ToolOutput(is_error=True)` |
| `error` | the exception class name, never its message or traceback (they may quote user content) |
| `duration_ms` | on the end event |
| `parent_id` | the parent span id |
| `llamaindex_workflow`, `llamaindex_agent`, `llamaindex_run_id` | see below |
| `via` | `{"name": "llamaindex", "version": <llama-index-core version>}` |
| `connector_dropped` | loss reporting, below |

Nothing else is copied: not `model_dict` as a whole, not the LLM call's `additional_kwargs` (they hold the tool objects), not the instrument tags (`llama-index-workflows` puts a summary of each step's input event there, which quotes content), not exception messages.

**What is hashed.** A chat message is reduced to its *view*: `{"role", "content"}`, where `content` is the text (one string, a list for several non-empty text blocks, `None` for none), plus `blocks` (the other blocks: images, documents, thinking, as their JSON), `tool_calls` (each `{"id", "name", "args"}`, whatever the shape: OpenAI tool call, `ToolSelection`, `ToolCallBlock`; counted once), `tool_call_id` and `name` from `additional_kwargs`. Usage, raw provider payloads and other `additional_kwargs` are left out, and empty text blocks are ignored (streaming adds one before tool calls), so a streamed answer hashes like the same answer returned at once (tested on recorded payloads). A string is hashed as its UTF-8 bytes, anything else as the RFC 8785 canonical JSON of its JSON form (SDK `content_sha256`).

### Agent identity

The sensor and the gateway attribute each declared event to the sending process (sensor) or to the agent of the gateway token (gateway), and keep the claimed agent as `data.declared_agent_id`. The claimed agent is chosen from an ordered list of sources, first non-empty wins:

| Source | Value |
| --- | --- |
| `tags` | the instrument tag `undenia_agent_id` (name: `undenia_agent_name`). Set by `undenia_agent("…")`, a context manager over LlamaIndex's `instrument_tags`, which LlamaIndex passes to every event and span of the block, workflow steps included (they copy the context). |
| `agent` | the LlamaIndex agent running the call: the nearest workflow step above whose input event names one (`AgentInput` / `AgentSetup.current_agent_name`), else the agent of the run (`FunctionAgent(name=…)`), else the last agent a step of this run named. In an `AgentWorkflow`, the current agent changes at each handoff, and tool calls are attributed to the agent that asked for them (tested with a handoff). LlamaIndex's default name `Agent` is skipped. |
| `workflow` | the class name of the workflow run above the call (`DueDiligenceWorkflow`), except the generic `Workflow` and `AgentWorkflow` |

Default order: `tags`, `agent`, `workflow`, then the configured default (`llamaindex`). The workflow class, the agent name and the run id are also recorded on every event (`llamaindex_workflow`, `llamaindex_agent`, `llamaindex_run_id`). Spans are walked upwards at most 64 levels.

One SDK client is kept per agent id (at most 256, least recently used one flushed and closed in the background), as in the other connectors. A caller can instead pass one SDK `Client`: every event is then declared under that client's agent.

### Set-up helpers

- `enable(recorder=None)` attaches the recorder (default: `default_recorder()`, built from the environment) to the root dispatcher; `disable()` detaches it. `UndeniaRecorder.attach(dispatcher=None)` / `detach()` do the same for one recorder and any dispatcher.
- `undenia_agent(agent_id, agent_name=None)` names the agent of a block; `with_mcp_server(tools, server)` names the MCP server of tools.
- `recorder_from_env()` reads `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_LLAMAINDEX_AGENT_FROM`, `UNDENIA_LLAMAINDEX_DEFAULT_AGENT`.

### Failure behaviour

The SDK's: `emit` only enqueues; the queue is bounded; a full queue drops the newest event and counts it; nothing raised inside the recorder reaches LlamaIndex (every handler method catches everything; errors go to `on_error` and the counters, and a broken `on_error` is ignored). LlamaIndex's dispatcher also ignores handler exceptions. The number of events the process could not send is chained in each following event as `connector_dropped`. Tests: a transport that hangs 2 s per batch does not slow 20 LLM calls, 20 tool calls and an agent run past 1.5 s; mapping functions that raise leave every result unchanged; in the end-to-end test, a call made while Undenia is unreachable succeeds in normal time and the loss is counted.

**No strict mode.** LlamaIndex's dispatcher calls handlers inside `try: ... except BaseException: pass` (`Dispatcher.event`, `span_enter`), so a handler cannot stop a call. A strict mode would need LlamaIndex to let handlers veto a call, or a wrapper around every LLM and tool; the gateway already makes recording a condition of a model call. Raised under open questions.

### Packaging

- PyPI `llama-index-instrumentation-undenia`, module `undenia_llamaindex`, in `integrations/llamaindex/`, Apache-2.0. Runtime dependency: `undenia` only.
- **`llama-index-core` is not declared**, as `openhands-sdk` is not declared by the OpenHands connector (design 0011): the connector is installed next to the application's LlamaIndex, and `llama-index-core` pulls packages this repository keeps out of its lock files (`pillow`, MIT-CMU, with an advisory published in December 2026 and no fixed release yet; `dirtyjson`, AFL / MIT). The supported range (`llama-index-core>=0.13,<0.15`) is documented and tested (importing the connector without LlamaIndex fails with a message that says what to install): CI installs LlamaIndex next to the locked environment at 0.13.0, 0.14.26 and the latest release. A side benefit: installing the connector never changes the application's LlamaIndex version.
- Release: tag `integration-llamaindex-v<version>`, PyPI trusted publishing with attestations.

## Security considerations

- No new signer and no change to the format: the connector uses existing declared kinds. Only the sensor or the gateway sign.
- Confidentiality: messages, prompts, answers, tool arguments and results are hashed in the application process. A Hypothesis property test asserts that no system prompt, prompt, answer, tool argument, tool result or free-form instrument tag appears in any emitted event, streaming or not, through a real agent run; the end-to-end test checks the exported chain for the same strings and for the provider key and the gateway token. A unit test checks the recorded fixtures hold no API key.
- `model_dict` is never copied: in 0.13 it still holds the API base and the default headers.
- Instrument tags are not copied (only `undenia_agent_id` / `undenia_agent_name` and the random run id are read): `llama-index-workflows` stores a summary of each step's input event there, and applications may store user ids.
- Hashes of short or guessable content can be brute-forced. This is true of every declared event; the documentation repeats it.
- Identity: the agent and workflow names come from the application, like every declared field; the sensor or gateway attribution (process or token) is what a reader trusts.
- Supply chain: no new runtime dependency besides the SDK. LlamaIndex and `llama-index-llms-openai` are installed in CI only, at pinned versions.

## Alternatives

- **LlamaIndex's legacy `CallbackManager`.** Still called, but deprecated in favour of the instrumentation module, and it has no span hierarchy.
- **OpenTelemetry / OpenInference** (`openinference-instrumentation-llama-index`) into the OTel receiver (design 0002). Spans carry prompts and outputs in clear by default and the attribute names change with the semantic conventions; the native handler hashes in the process and needs no collector.
- **Wrapping LLMs and tools.** Exact, and would allow a strict mode, but every LLM and tool of every agent must be wrapped; the dispatcher reaches them all, including prebuilt agents and handoff tools.
- **Workflow events (`ToolCall` / `ToolCallResult`) through `handler.stream_events()`.** Only for agents the application streams, and the application must forward them; spans need nothing.
- **A `tool.*` kind for local tools.** Clearer, but needs a SPEC change; see open questions.

## Validation

- Fixtures recorded from `llama-index-core` 0.14.26 and `llama-index-llms-openai` 0.9.1 against a local fake OpenAI provider by `tests/capture.py` (chat call, streamed call, failed call, failed stream, completion, agent with a tool call, agent with a failed tool call, streamed agent; content made of markers, no keys), replayed through the recorder with LlamaIndex not running, on both ends of the supported range.
- Integration tests against real `llama-index-core` (0.13.0 and 0.14.26 locally and in CI, latest weekly) with a scripted function-calling LLM: direct sync, async and streamed chat and completion calls, failures before and during a stream, `FunctionAgent` (plain and streamed), `ReActAgent`, an `AgentWorkflow` with a handoff, a custom `Workflow`, tools that raise or report errors, a tool taking the workflow `Context`, direct tool calls, tool adapters, self-calling LLMs, nested LLMs, concurrent agents and threads.
- `integrations/llamaindex/e2e/run.py`: a `FunctionAgent` using LlamaIndex's `OpenAI` LLM pointed at `undenia-gateway` in front of a fake OpenAI provider, with the connector declaring to the same gateway over TLS; a tool-using agent, a streamed agent named with `undenia_agent()`, a failing LLM call and a call while Undenia is unreachable. The export verifies as intact with `undenia-verify` and `undenia-verify-py`, holds the gateway's observed events and the declared pairs attributed to the application's gateway token with the LlamaIndex agent as `declared_agent_id`, declared response ids matching the gateway's, and no prompt, system prompt, answer, tool argument, result, provider key or token.

## Open questions

- Should local tools get a dedicated `tool.call` / `tool.result` kind (SPEC change, sensor and gateway allow-lists)?
- Should retrievals be recorded (query hash, retrieved node ids and scores)? For document agents, "what the agent read" matters as much as what it answered. It needs a SPEC kind (`retrieval.*`?) first.
- Strict mode: would LlamaIndex accept a way for a span handler to veto a call (an exception type the dispatcher re-raises)? Until then, the gateway is the enforcing path.
- Does LlamaIndex want this package in `llama-index-integrations/` (phase 4)?
- Should `llama-index-tools-mcp` keep the server of each tool (for example in `ToolMetadata`), so that `with_mcp_server()` becomes unnecessary?
