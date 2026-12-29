# 0033 — smolagents (Hugging Face): OpenTelemetry setup

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #79 (connector roadmap RFC #19); depends on the OpenTelemetry receiver (#51, design 0002)

## Summary

The OpenInference instrumentation of smolagents (`openinference-instrumentation-smolagents`) describes every model call and tool call with OpenTelemetry spans. The connector is a **verified setup**, not a package: the standard OTLP/HTTP exporter sends those spans to `undenia-gateway`'s receiver (`POST /v1/otlp/traces`, design 0002), which turns them into declared `llm.*` / `mcp.*` events, chained and signed by the gateway, with content hashed at reception. The receiver's OpenInference table reads them as they are: no change to the gateway.

## Motivation

Teams building agents with smolagents want to prove afterwards what their agents did without changing how they work. What was missing is a tested setup and the list of gaps.

## Design

### Settled questions (#79)

| Question | Answer |
| --- | --- |
| Releases | smolagents **1.26.2** with instrumentation **0.1.57** (newest, tested); oldest supported **1.24.0** with **0.1.33**, the first release of the instrumentation that records streamed calls |
| Are tool results on the spans? | Yes: `output.value` of the `TOOL` span, with the arguments in `input.value`. Both are hashed |
| Agent identity | The service name (gap 2) |

### Captured spans

`fixtures/capture.py` runs the four cases of `e2e/app.py` (a model call asking for a tool, the tool call and the answer; the same streamed; a failed model call; a failed tool call) on both ends of the range. The requests are scrubbed and stored in `integrations/smolagents/tests/fixtures/`.

| Span kind | Attributes read | Undenia events |
| --- | --- | --- |
| `LLM` | `llm.model_name`, `llm.provider`, `llm.token_count.*`, `input.value`, `llm.input_messages.*`, `llm.tools.*`, `output.value`, `llm.output_messages.*` | `llm.request` + `llm.response` |
| `TOOL` | `tool.name`, `input.value`, `output.value` | `mcp.call` + `mcp.result`, `server: <service name>:local` |
| `AGENT`, `CHAIN` | none | none, context |

### Gaps

1. **A failed model call names neither its model nor its provider.** The instrumentation writes them after the answer. The event has `model: unknown` and the exception's type.
2. **The agent's name is only in the span's title** (`<name>.run`). The receiver does not read titles: `declared_agent_id` is the service name. The guide asks for one service name and one token per application.
3. **No tool call id on the tool span**: `call_id` is the span's id.
4. **`final_answer` is a tool like the others**: a run has one more tool call than its author expects.
5. **`CodeAgent`**: the code runs inside smolagents; only the tools it calls have a span.

### Trust model

Unchanged from design 0002. The application declares; the gateway attributes every event to its token. The application can omit or invent spans; it cannot alter what is chained. For evidence of what really reached the provider, the model calls also go through the gateway's LLM proxy; the end-to-end check does both.

### Failure behaviour

Spans leave from OpenTelemetry's batch processor (background thread, bounded queue). `tests/test_failure_isolation.py` times the agent against a slow, refusing, failing and unreachable gateway and with a full queue: it is not slowed.

## Security considerations

- Content reaches the gateway in clear inside TLS; nothing is stored in clear. A property test runs the agent on generated prompts, answers, arguments and results and looks for them in the export.
- Exception messages can hold content: only the exception's type and a hash of the message are kept.
- The gateway token goes in a header, never in the URL.

## Alternatives

- **A native connector** (`step_callbacks`): better agent names, at the price of a package to maintain and install. To reconsider if users ask.
- **`undenia-gateway` as the provider's address only**: no tool calls.

## Open questions

- Read the agent name from the span title for this instrumentation (`<name>.run`)?
