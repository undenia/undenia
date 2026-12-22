# 0006 — OpenAI Agents SDK connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #55 (connector roadmap, RFC #19)

## Summary

`openai-agents-undenia` (Python, module `openai_agents_undenia`) and `@undenia/openai-agents` (TypeScript) are tracing processors for the [OpenAI Agents SDK](https://github.com/openai/openai-agents-python) ([JavaScript](https://github.com/openai/openai-agents-js)). Registered with `add_trace_processor()` / `addTraceProcessor()`, they turn every finished generation, response, function tool call and MCP call of an agent run into Undenia **declared** events (`llm.request` / `llm.response`, `mcp.call` / `mcp.result`, SPEC §6). Handoffs and guardrails ride along as extra members of the next events, and a guardrail whose tripwire fires is also declared as `approval.decided` with decision `denied`. The events go to the local sensor or to `undenia-gateway` through the existing SDK clients, which hash every body before it leaves the process. The connector never signs anything.

## Motivation

The Agents SDK has a tracing API designed for external processors, and its documentation lists them. One processor records what every agent of an application did (which agent called which model, which tool, which handoff, which guardrail stopped the run) without changing the agents' code. It is a P1 connector of RFC #19.

## Design

### Versions

| | Lowest supported | Latest tested when written |
| --- | --- | --- |
| Python `openai-agents` | 0.17.0 (with `openai` 2.36.0, the release of the same week: 0.17.0 does not work with later `openai` 2.x releases, whatever the connector) | 0.29.0 (`openai` 3.74.1) |
| JavaScript `@openai/agents-core` | 0.20.0 | 0.25.0 |

Python 3.11 or newer (as the LiteLLM connector: 3.10 is end of life). Node.js 22 or newer. CI runs the lowest, the locked and the latest versions, and the latest every week.

### Hooks

| Processor method | Use |
| --- | --- |
| `on_trace_start` / `onTraceStart` | Remembers the workflow name of the trace |
| `on_span_start` / `onSpanStart` | Remembers the span's parent and, for agent spans, the agent name. Nothing else: span start is only used to know the enclosing agent; start and end times are read from the span when it ends |
| `on_span_end` / `onSpanEnd` | Maps the span to events (below) and enqueues them |
| `on_trace_end` / `onTraceEnd` | Forgets the trace's state |
| `force_flush` / `forceFlush`, `shutdown` | Flush / flush and close the SDK clients |

`on_function_tool_call_id` is not used: the SDK documents the id as untrusted and potentially sensitive, and the span id already identifies the call.

Both events of a pair are emitted when the span ends. `started_at` and `ended_at` carry the span's times (SPEC §3 format). Memory is bounded: at most 100,000 open spans and 10,000 open traces are remembered (oldest dropped first), and everything about a trace is dropped at its end.

### Mapping

| Span data | Undenia kinds | Members |
| --- | --- | --- |
| `GenerationSpanData` (Chat Completions, LiteLLM and any-llm models) | `llm.request` + `llm.response` | `api: "chat_completions"`, `model`, `provider`, `api_host`, `request_id` = span id, `body_sha256` of `input` (request) and `output` (response), `tokens_in`/`tokens_out` from `usage.input_tokens`/`output_tokens` |
| `ResponseSpanData` (Responses API) | `llm.request` + `llm.response` | `api: "responses"`, `provider: "openai"`, `model` and `response_id` from the response, `request_id` = span id, `body_sha256` of `input` and of the `Response` object (JSON form), tokens from `usage` |
| `TranscriptionSpanData`, `SpeechSpanData` | `llm.request` + `llm.response` | `api: "transcription"` / `"speech"`, hashes of the input and output (audio as its base64 data) |
| `FunctionSpanData` | `mcp.call` + `mcp.result` | `server` = `mcp_data.server` for MCP tools, else `openai-agents:local`; `tool` = function name; `call_id` = span id; `args_sha256` of the raw argument string the model produced; `result_sha256` of the output |
| `MCPListToolsSpanData` | `mcp.call` + `mcp.result` | `server`, `tool: "tools/list"`, `args_sha256` of `{}`, `result_sha256` of the list of tool names |
| `GuardrailSpanData` | extras; `approval.decided` when triggered | see below |
| `HandoffSpanData` | extras | see below |
| `AgentSpanData` | none | names the agent of its child spans |
| task, turn, custom, speech group spans | none | counted as `spans_ignored` |

Members on every event: `trace_id`, `span_id`, `parent_span_id`, `workflow` (the trace name), `started_at`, `ended_at`, and `via: {"name": "openai-agents", "version": <Agents SDK version>}`. Never `source`: the sensor and the gateway reserve that member and set it to `"declared"`.

`provider`: from the host of `model_config.base_url` when the SDK records it (`api.openai.com` → `openai`, `*.openai.azure.com` → `azure-openai`, any other host → `openai-compatible`), else the prefix of a LiteLLM-style model name (`anthropic/…` → `anthropic`), else `unknown` (`openai` for the Responses API, transcription and speech). Only the host of a base URL is kept, never its path or query.

Errors: when the span carries a `SpanError`, the second event gets `error`. Its value is the SDK's own message when it is one of a fixed list of constant strings the SDK writes (`Error getting response`, `Error running tool (non-fatal)`, …), and `"error"` otherwise. The JavaScript SDK puts the provider's message in some errors (`400 bad request`), and messages can quote user content, so nothing else is copied. Error `data` is never copied.

Nothing else from the span is copied. In particular never `model_config` (except the base URL host), tool definitions, the trace's `group_id` or `metadata` (they often hold a conversation or user id), the tool call id, or error details.

### Settled points of the story

**Does `trace_include_sensitive_data=False` remove inputs before processors see them?** Yes, checked on both SDKs. With it off, the models never fill `input`/`output` (generation), `input`/`response` (Python response spans) or `_input`/`_response` (JS response spans), and the runner never fills function `input`/`output` (Python leaves `None`, JS leaves `""`). Usage, model names, response ids (on official endpoints only) and error labels are still there. The connector hashes what is there; when the request side is absent it adds `content_withheld: true` to both events of the pair and uses the hash of empty bytes. A response that is absent while the request is present (and no error is recorded) means the call produced none, a failure that older SDKs do not mark on the span: it gets `response_missing: true` (`result_missing: true` for tools). A reader can therefore tell "the application chose not to trace content" from "there was nothing".

**Handoffs and guardrails: extras now, new kinds later?** Extras now, plus one existing kind:

- A handoff span ends in the turn of the agent that hands off. Its `from_agent` and `to_agent` are kept and added as `handoff_from` / `handoff_to` to the next pair of events of the same trace, which is the receiving agent's first model call.
- Each guardrail span adds its name to `guardrails` (and to `guardrail_triggered` when its tripwire fires) on the next pair of events of the trace.
- A triggered guardrail stops the run, so there may be no next event. It is therefore also declared at once as `approval.decided` with `request_id` = span id, `action: "guardrail"`, `approver: "guardrail:<name>"`, `decision: "denied"`, `guardrail`, `automated: true`. An approval is the closest existing kind: an automated check that refused to let the run go on. `guardrail_approvals=False` (`guardrailApprovals: false`) turns it off.
- Dedicated kinds (`agent.handoff`, `guardrail.checked`) would read better; they need a SPEC change and a change to the kinds the sensor and the gateway accept from SDKs. Proposed as an open question below.

**Tool calls that are not MCP calls.** Local function tools are declared as `mcp.call` / `mcp.result` with `server: "openai-agents:local"`, as the SDKs' `trace_tool` helpers do. MCP tools keep their server name. A dedicated `tool.*` kind would need a SPEC change first; raised below. Hosted tools (web search, file search, code interpreter, computer use run by OpenAI) have no function span: they are part of the model response, so they are covered by the response hash only.

### Agent identity

The sensor and the gateway attribute each declared event to the sending process (sensor) or to the agent of the gateway token (gateway), and keep the claimed agent id as `data.declared_agent_id`. The connector claims, in order (`agent_from`, default `agent`, `workflow`): the name of the closest enclosing `AgentSpanData`, then the trace's workflow name, then `default_agent_id` (`openai-agents`). Values are cut to 256 bytes (id) and 1,024 bytes (name). One SDK client is kept per agent id, at most 256; the least recently used one is flushed and closed in the background.

### Failure behaviour

The default and only mode is the SDKs': `emit` enqueues; the queue is bounded; a full queue drops the newest event and counts it; nothing raised inside the connector reaches the agent (errors go to `on_error` and to the counters). The number of events the process could not send is chained in each following event as `connector_dropped`.

Every processor method catches everything itself. This matters most in JavaScript: the SDK's `MultiTracingProcessor` does not catch processor errors, and `Span.end()` does not await the processor, so a rejected promise would surface as an unhandled rejection in the host process. The JS processor's methods always resolve.

There is no strict mode. `on_span_end` runs after the call, and the Python SDK swallows (and logs) processor exceptions, so a processor cannot refuse a call. Teams that need every model call recorded whatever happens to the application put `undenia-gateway` on the model path: the gateway records what leaves for the provider, signed by construction.

Cost on the agent's thread: the processor hashes inputs and outputs synchronously in `on_span_end` (the span's lists may be reused by the SDK afterwards, so they are not handed to another thread). `bench/overhead.py` measures about 0.4 to 0.6 ms per call span at the median on a shared 2-vCPU container, small next to a model call.

### Packaging

- Python: distribution `openai-agents-undenia`, module `openai_agents_undenia`, in `integrations/openai-agents/`, Apache-2.0. Dependencies: `undenia` and `openai-agents>=0.17,<1`. `install()` registers the processor (`exclusive=True` replaces the SDK's default exporter to the OpenAI traces dashboard), `processor_from_env()` reads `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_OPENAI_AGENTS_AGENT_FROM`, `UNDENIA_OPENAI_AGENTS_DEFAULT_AGENT`.
- TypeScript: `@undenia/openai-agents` in `integrations/openai-agents/js/`, ESM and CommonJS, depends on `@undenia/sdk`, peer dependency `@openai/agents-core >=0.20.0 <1`.
- One release workflow and one tag (`integration-openai-agents-v*`) publish both, with PyPI trusted publishing and npm provenance (OIDC, no long-lived token). The two packages share a version number.

## Security considerations

- No new signer and no format change: existing declared kinds only. Only the sensor or the gateway sign.
- Confidentiality: prompts, messages, responses, tool arguments and results, MCP results and audio are hashed in the agent's process. Property tests (Hypothesis, fast-check) assert that no generated string appears in any emitted event, and the end-to-end test asserts that the gateway's export contains no prompt, answer, argument, result, provider key or token.
- Error messages are allowlisted: the JS SDK puts provider messages in some span errors.
- Hashes of short or guessable content can be brute-forced; this is true of every declared event and is repeated in the documentation.
- Identity: the agent and workflow names are chosen by the application, so they are claims (`declared_agent_id`). The gateway token or the process is the attribution.
- The connector reads span data only: no network call of its own except to Undenia, no monkey-patching.
- Supply chain: dependencies pinned with hashes in `uv.lock` and `pnpm-lock.yaml`; licenses all in the allowed list.

## Alternatives

- **OpenTelemetry instrumentation of the Agents SDK**: generic, but spans would carry prompts unless every exporter redacts them, and the mapping to declared kinds would live in a collector. Kept for the generic OTel receiver on the roadmap.
- **A custom `Model` wrapper**: sees prompts and answers, but not tools, handoffs or guardrails, and requires changing every agent.
- **Only the gateway**: records what leaves for the provider, signed by construction, but does not know which agent asked, which tool ran locally, or which guardrail stopped the run. Both together give the full picture; the guide recommends it.

## Validation

`integrations/openai-agents/e2e/run.py` runs on loopback: a fake OpenAI provider, `undenia-gateway` in front of it, agents of the Python SDK (and, with `--js`, of the JavaScript SDK) whose OpenAI client points at the gateway's `/openai/v1` route with a gateway token, and the processor declaring to the same gateway with the same token. Scenarios: a triage agent handing off to an analyst that calls a function tool (Responses API), a streamed Chat Completions run, a run with `trace_include_sensitive_data=False`, a failing model call and a guardrail tripwire. The export verifies as intact with `undenia-verify` and `undenia-verify-py`; it holds the gateway's observed `llm.*` events and the connector's declared events, attributed to the token's agent, with the agent names as `declared_agent_id`, the handoff on the analyst's first call, `content_withheld` where content was off, the failure label and the denied approval; no prompt, answer, argument, result, key or token appears in it.

Unit tests replay spans recorded from the real SDKs (`tests/fixtures/spans.json`, `js/test/fixtures/spans.json`, regenerated by `tests/fixtures/capture.py` and `CAPTURE=1 pnpm vitest run test/capture.test.ts`). Integration tests run the real SDKs with a fake provider, real function tools and a real MCP server over stdio.

## Open questions

- Dedicated declared kinds for handoffs and guardrails (`agent.handoff`, `guardrail.checked`), and for non-MCP tools (`tool.call` / `tool.result`)? Each needs a SPEC §6 change and the sensor and the gateway to accept them from SDKs.
- Should `tool_call_id` (the model's id of the function call, via `on_function_tool_call_id`) be recorded, hashed, to link a tool call to the model response that asked for it?
- Should the Responses API's model be recovered when content is withheld (it is only in the `Response` object), for example from the agent's model setting?
