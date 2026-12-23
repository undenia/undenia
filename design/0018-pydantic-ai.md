# 0018 — Pydantic AI connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #64 (connector roadmap RFC #19); depends on the OpenTelemetry receiver (#51, design 0002)

## Summary

Pydantic AI already describes every model call and every tool call with OpenTelemetry spans that follow the GenAI semantic conventions. The connector is therefore a **verified setup**, not a new mapping: the application exports its spans with the standard OTLP/HTTP exporter to `undenia-gateway`'s receiver (`POST /v1/otlp/traces`, design 0002), which turns them into declared `llm.*` / `mcp.*` events, chained and signed by the gateway, with content hashed at reception. This design records what Pydantic AI emits across its supported releases, checks every field the receiver maps, and adds a thin optional helper package, `undenia-pydantic-ai`, because spans lack one essential thing in part of the range: the agent name.

## Motivation

Teams building agents with Pydantic AI want to prove afterwards what their agents did without changing how they work. Pydantic AI's instrumentation is on by default in many deployments (through Logfire), content capture included. What was missing is a tested setup, the guarantee that nothing essential is lost across releases, and the list of gaps.

## Design

### Settled questions (#64)

| Question | Answer |
| --- | --- |
| Releases | Latest: **2.83.0** (19 December 2026). Last 1.x: **1.107.12** (9 December 2026). Oldest supported: **1.0.0** (5 September 2025, first stable API). Supported range `pydantic-ai-slim>=1.0,<3`. Pydantic AI 1.0.0 needs `opentelemetry-api` with the `opentelemetry._events` module (1.37 and older work); the CI's lowest job pins OpenTelemetry 1.35. |
| Which semconv version, tool call results? | Pydantic AI writes the GenAI attributes of semconv 1.37+ (`gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.definitions`, `gen_ai.provider.name` in later releases, `gen_ai.system` in 1.0) under its own instrumentation scope `pydantic-ai`, **without a schema URL** (so `data.semconv` stays unset). Its own data-format version (`InstrumentationSettings(version=...)`, unrelated to the package version) decides the details: format 2 (1.x default) names tool spans `running tool` with `tool_arguments` / `tool_response`; format 3+ names them `execute_tool <tool>` with `gen_ai.tool.call.arguments` / `gen_ai.tool.call.result`; format 5 is the 2.x default. **Tool results are emitted** (`tool_response` or `gen_ai.tool.call.result`) and become `result_sha256`. |
| Content capture on by default? | **Yes**: `include_content=True` is the default in every supported release (unlike the OpenTelemetry contrib instrumentations). Logfire scrubs values that look sensitive before export, which changes the hashed text: the guide recommends `scrubbing=False` for spans sent to Undenia. |

### Captured spans (fixtures)

`e2e/app.py` runs one agent with two tools through five cases: a model call that asks for a tool, the tool call and the final answer; a streamed call; a failed model call (429); a failed tool call (the tool raises); a `FallbackModel` whose first model fails. `fixtures/capture.py` captures its OTLP requests (one span each) for 1.0.0, 1.107.12 and 2.83.0 into `integrations/pydantic-ai/tests/fixtures/` (placeholder content, stack traces replaced). What they show:

| Span | 1.0.0 | 1.107.12 | 2.83.0 |
| --- | --- | --- | --- |
| model call | `chat <model>`, `gen_ai.operation.name=chat`, `gen_ai.system`, request/response model, tokens, content; no response id, finish reasons or conversation id | same + `gen_ai.provider.name`, `gen_ai.response.id`, `finish_reasons`, `gen_ai.conversation.id`, `gen_ai.agent.name` | same as 1.107 |
| tool call | `running tool`, `gen_ai.tool.name`, `gen_ai.tool.call.id`, `tool_arguments`, `tool_response` (no operation name); a `running tools` wrapper without GenAI attributes | `running tool` + `gen_ai.operation.name=execute_tool`, `gen_ai.agent.name` | `execute_tool <tool>`, `gen_ai.tool.call.arguments` / `result` |
| run | `agent run`, agent named **`agent_name` only** | `agent run`, `gen_ai.agent.name`, `operation=invoke_agent` | `invoke_agent <agent>` |
| failed model call | status ERROR + message, no input messages | ERROR, `exception` event | same |
| failed tool call | status ERROR + message `RuntimeError: ...` | ERROR, `exception` event (`exception.type`) | same, no status message |
| fallback | only the answering `chat` span | same | answering `chat` span **plus a `model request attempt <model>` child per failed attempt** (`gen_ai.request.model`, provider, `pydantic_ai.model_request.attempt`, no operation name, no agent name) |

Agent names on model and tool spans appear in **1.74.0** (checked release by release: 1.73.0 has none, 1.74.0 has them on model and tool spans). 1.1.0 already names the run span with `gen_ai.agent.name`.

### Mapping checks

`tests/test_fixtures.py` checks, on each captured release, every attribute the receiver's GenAI table reads (`gateway/src/otlp/tables.rs`): provider, model, tokens, response id, finish reasons, conversation id, agent name, tool name, call id, the request, response, argument and result content attributes, and the error sources. `tests/test_gateway.py` replays the fixtures through a real gateway and asserts the events: six model calls (seven in 2.x: the fallback's failed attempt is recorded too) and two tool calls per release, `body_sha256` / `args_sha256` / `result_sha256` equal to the documented hash computed from the fixture's own attribute values, `error = RuntimeError` and `result_missing` for the failed tool call, `error` and `body_missing` for the failed model call, tokens and response ids, agent identity, nothing in clear, export intact with both verifiers.

| Pydantic AI span | Undenia events | Result |
| --- | --- | --- |
| `chat <model>` | `llm.request` + `llm.response` | mapped; streamed calls identical |
| `running tool` / `execute_tool <tool>` | `mcp.call` + `mcp.result`, `server` = `<service.name>:local` | mapped (the receiver already reads `tool_arguments` / `tool_response`) |
| `agent run` / `invoke_agent <agent>` | none (context) | names the agent; 1.0.0 through `agent_name` (gap 2, fixed in the receiver) |
| `running tools` (1.x) | none | ignored (no GenAI attribute) |
| `model request attempt <model>` (2.x) | `llm.request` + `llm.response` (failed), beside the answering call | gap 1, fixed in the receiver (#139) |

### Gaps

1. **Receiver: fallback attempts drop the answering call (2.x).** A `model request attempt` span has `gen_ai.request.model` and no `gen_ai.operation.name`, so `gen_ai_classify` reads it as a `chat` model call; being a model-call child of the answering `chat` span, the innermost-call rule then skips the parent. Result: the failed attempt is recorded (without content), the call that produced the answer is not. Pydantic AI says the span is "deliberately not named `chat`, so model-call views don't count it as a model call". Proposed fix, in the receiver (`gateway/src/otlp/`, out of this story's scope, see the PR's coordinator follow-ups): spans carrying `pydantic_ai.model_request.attempt` are recorded as their own failed model call (they were billed) but never suppress their parent; at least, the request-model fallback classification must not apply to them. **Fixed (#139)**: the GenAI table lists `pydantic_ai.model_request.attempt` as an attempt marker (`Table::attempt_markers`); such a span is recorded as its own failed model call (`operation: chat`, the attempted model, `error`, `body_missing`) and never marks its parent as a wrapper, so the answering `chat` span is recorded with its content hashes. Pydantic AI opens the span only once the attempt has failed, so the answering attempt is never counted twice. Other model-call children still make their parent a wrapper. `test_fallback_answer_is_recorded` passes on every release (no longer an `xfail`).
2. **Pydantic AI 1.0: agent named `agent_name` only.** The receiver reads `gen_ai.agent.name`, so every call of 1.0.0 falls back to `service.name`. Fixed by the helper; **also fixed in the receiver (#139)**: on spans of the `pydantic-ai` scope that no table names, it reads `agent_name` (`tables::scope_agent_name`), so calls exported in the same request as their run span keep the agent without the helper. Calls exported before their run span still need the helper (gap 3).
3. **Pydantic AI 1.0 to 1.73: calls carry no agent name.** Only the run span names the agent, and it ends last. When a run spans more than one export batch (5 s by default) its calls reach the gateway first and are named after `service.name`. Fixed by the helper.
4. **Pydantic AI: a failed model call carries no input messages** (`body_missing` on its `llm.request`). Framework behaviour, documented.
5. **Data format 1 and `event_mode="logs"` (1.x)** put the messages in an `events` attribute or in log records, which the receiver does not read: the messages are not covered by `body_sha256`. Documented; the default format is fine.

### The helper package

`undenia-pydantic-ai` exists for gaps 2 and 3 and to make the setup one call; it adds no mapping and never touches content.

- `AgentNameProcessor` (an OpenTelemetry `SpanProcessor`): when a span starts, if it has no `gen_ai.agent.name`, it gets the name of its nearest ancestor that has one (or Pydantic AI 1.0's `agent_name` on a `pydantic-ai` span, which is also copied to `gen_ai.agent.name`). Names are remembered per open span (bounded, 10,000, oldest dropped) and forgotten when the span ends. Exceptions are counted, never raised.
- `instrument(endpoint, token, ...)`: an own `TracerProvider` (resource `service.name` / `service.version`, `ParentBased(ALWAYS_ON)`, not set as global), the processor, a `BatchSpanProcessor` (bounded queue, 2048 by default, batch ≤ queue) around a `CountingExporter` around the OTLP/HTTP exporter (gzip, `Authorization: Bearer`, timeout 5 s, `UNDENIA_CA_FILE`, mTLS files), and `Agent.instrument_all(InstrumentationSettings(include_content=True, include_binary_content=False))`. With `tracer_provider=` (Logfire's, an existing setup) it adds its processors there instead. Configuration errors raise `ValueError` at startup: no endpoint or token, credentials or a query in the URL, plain `http` to a non-loopback host unless `allow_insecure_http`, a multi-line token. Nothing raises afterwards.
- Dependencies: `pydantic-ai-slim>=1.0,<3`, `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http` `>=1.35,<2` (1.35 is the first exporter whose timeout bounds its retries; older ones retry for up to 64 s).
- Distribution: PyPI (`undenia-pydantic-ai`, trusted publishing, tag `integration-pydantic-ai-v*`). The documentation also shows the setup without the package.

### Trust model

Unchanged from design 0002. The application declares; the gateway attributes every event to the token, keeps the agent named by the spans as `declared_agent_id`, writes `via = {service.name, service.version}` and never trusts `source` from a client. The application can omit or invent spans; it cannot alter what is chained. Content travels in clear (over TLS) to the gateway, which hashes it at reception and drops it; teams that refuse that set `otlp.content: reject` and `include_content=False`. The helper only adds an agent-name attribute that the application could set anyway. For evidence signed by construction the model calls also go through the gateway's LLM proxy (the end-to-end test does both).

### Failure behaviour

Spans leave from the batch processor's thread. A gateway that is down, slow (3 s per request), refusing the token (401) or failing (500, 503), and a full queue, never break or slow the agent (`tests/test_failure_isolation.py`, timed against a baseline; `e2e/run.py` with the gateway down and a refused token, both setups). Export failures are counted in `stats()`.

## Security considerations

- Content reaches the gateway in clear inside TLS; nothing is stored or logged in clear (test: the property test generates arbitrary prompts, tool arguments, results and answers, runs a real agent through a real gateway and checks that none appears in the export, raw or JSON-escaped; the end-to-end check does the same with fixed marks, the provider key and the gateway token).
- The gateway token goes in a header, never in the URL; the helper refuses URLs with credentials or queries, and plain `http` off loopback.
- Logfire scrubbing changes content before hashing; documented.
- Fixtures hold only placeholder marks (tested: no key, no local path, no `Bearer`).

## Alternatives

- **A native connector declaring through the Python SDK** (Pydantic AI hooks or `Capabilities`), as for LiteLLM: would hash in-process, but duplicates what the receiver already does, and Pydantic AI's instrumentation is what teams already run. Rejected; may be reconsidered if content must never leave the process even in TLS.
- **Fixing gap 1 in the helper** (marking attempt spans with a non-inference operation name): changes the telemetry for every other backend fed by the same provider. Rejected; the fix belongs in the receiver.
- **No helper at all**: gaps 2 and 3 would remain for Pydantic AI 1.0 to 1.73. The helper is about 200 lines and optional.

## Validation

- Unit tests of the helper (processor, exporter, setup), mapping checks on the fixtures, integration tests with a real Pydantic AI and a fake provider (no network, no key), failure isolation, gateway replay of the fixtures with both verifiers, live long-run agent naming through the gateway, property test of no leak. Coverage 99 %.
- `e2e/run.py`: model calls through the gateway's LLM proxy, spans to its receiver, plain OpenTelemetry and helper setups, the two examples, refused and unreachable gateway; export verified with `undenia-verify` and `undenia-verify-py`. Run locally with Pydantic AI 2.83.0 (OpenTelemetry 1.46) and 1.0.0 (OpenTelemetry 1.35).
- CI `integrations-pydantic-ai.yml`: lowest (1.0.0 + OpenTelemetry 1.35), locked, latest; end-to-end on locked and lowest; weekly canary that opens an issue.

## Open questions

- Settled (#139): gap 1, attempts are recorded as failed calls without suppressing their parent (they were billed); gap 2, the receiver reads `agent_name` on `pydantic-ai` spans.
- Phase 4 (community: a link in Pydantic AI's observability docs) is for a maintainer once the page is live.
