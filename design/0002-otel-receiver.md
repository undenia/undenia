# 0002 — OpenTelemetry GenAI receiver

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #51 (connector roadmap, RFC #19)

## Summary

`undenia-gateway` gets an OTLP/HTTP trace receiver, `POST /v1/otlp/traces` on its agent listener, behind the gateway token. Spans that describe a model call or a tool call (OpenTelemetry GenAI semantic conventions, OpenInference, Vercel AI SDK `ai.*` telemetry) become Undenia **declared** events: `llm.request` + `llm.response` and `mcp.call` + `mcp.result` (SPEC §6), chained and signed by the gateway like the events of `POST /v1/declared`. Content (messages, prompts, completions, tool arguments and results) is reduced to SHA-256 when the request is decoded and never stored, logged or copied.

## Motivation

Many agent frameworks already emit OpenTelemetry GenAI spans (LangGraph, CrewAI, Strands, Pydantic AI, Microsoft Agent Framework, Vercel AI SDK, Mastra, Codex CLI, Gemini CLI...). One receiver turns all of them into evidence without a connector per framework and without changing application code: the team adds an exporter (or one more exporter on its collector). Several connector stories depend on it.

## Design

### Settled questions

| Question (#51) | Decision |
| --- | --- |
| Gateway route or separate service? | **Gateway route.** Events are chained and signed with the gateway's key, attributed with its tokens, rate limited and journaled like everything else it records, and the receiver ships with the gateway image and Helm chart. A standalone mode for the community server can reuse `gateway/src/otlp/` later. |
| Which semconv versions, and how to detect them? | Read every version from semconv **1.26** (`gen_ai.system`, `gen_ai.content.prompt` / `gen_ai.content.completion` events, `gen_ai.usage.prompt_tokens`) through **1.37+** (`gen_ai.provider.name`, `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.call.arguments` / `result`) and the standalone `semantic-conventions-genai` v0.1.0 (structured `AnyValue` content, `gen_ai.client.inference.operation.details` events). No version switch is needed: each table lists the old and new names in order of preference. The version is recorded as `data.semconv` when the scope or resource carries a schema URL (`https://opentelemetry.io/schemas/1.37.0`). Tested: semconv 1.30 and 1.37 (OpenTelemetry Python openai-v2 2.4b0), Pydantic AI 1.107, Vercel AI SDK 7.1 GenAI integration. |
| Sampling | Sampled-out spans are never exported, so sampled traces give incomplete evidence. The guide says so and recommends `parentbased_always_on` (or no sampling) for traces with GenAI spans, and no tail sampling in front of the gateway. |
| Refuse spans with content in clear? | **No by default**: content is hashed at reception (`otlp.content: hash`), because content capture is what makes the hashes useful and most teams already send it to their tracing backend. Teams that do not want clear text to transit to the gateway set `otlp.content: reject`: spans carrying content are refused (OTLP `partial_success.rejected_spans`), and they keep capture off in their instrumentations. |

### Trust model

- The application **declares**. The gateway attributes every event to the agent of the gateway token (never to anything in the spans), marks it `data.source = "declared"` (set by the gateway, never by the client), keeps the agent named by the spans as `data.declared_agent_id` / `declared_agent_name`, and writes `via = {name: service.name, version: service.version}`.
- Someone who controls the application can omit spans or invent them. They cannot change or remove events already chained. For evidence that is signed by construction, the model calls also go through the gateway's LLM proxy (the end-to-end test does both: the gateway records what left for the provider and what the application declared).
- Spans arrive after the fact (when they end). The event `time` is the reception time; `started_at` / `ended_at` carry the span times.

### Receiver

- Route `POST /v1/otlp/traces`, explicitly routed before the LLM proxy fallback, inside the agent-token middleware (`401` without a valid token, per-agent request rate limit) and the global concurrency limit.
- Encodings: `application/x-protobuf` (also `application/protobuf`) and `application/json` (OTLP JSON: hexadecimal ids, integer or named enums, lowerCamelCase or snake_case names, 64-bit integers as numbers or strings). `Content-Encoding: gzip` or none; anything else `415`.
- Limits: `max_body_bytes` (4 MiB, before decompression), `max_decompressed_bytes` (16 MiB, gzip read through a bounded reader), `max_spans_per_request` (10,000), `spans_per_minute` per token (60,000, token bucket weighted by spans), `AnyValue` nesting (32 levels in JSON, prost's recursion limit in protobuf).
- Answers follow OTLP/HTTP: `200` with `ExportTraceServiceResponse` (in the request's encoding), with `partial_success` when spans are refused; `400` / `413` / `415` with a `google.rpc.Status` body (not retried by exporters); `429` and `503` with `Retry-After` (retried).
- The OTLP messages are declared with `prost` in `gateway/src/otlp/proto.rs` (only the fields read; unknown fields are skipped). The `opentelemetry-proto` crate is not used: its trace types pull the OpenTelemetry SDK into the gateway.

### Mapping

One table per convention (`gateway/src/otlp/tables.rs`); a span follows the first table that detects it: Vercel AI (`ai.operationId`), then OpenInference (`openinference.span.kind`), then GenAI (`gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.system`, `llm.request.type`, `gen_ai.agent.*`, `gen_ai.tool.name`).

| Span | Undenia kinds | Notes |
| --- | --- | --- |
| GenAI `chat`, `text_completion`, `generate_content`, `embeddings`; OpenLLMetry `llm.request.type`; legacy span with a model and no operation | `llm.request` + `llm.response` | `provider` = `gen_ai.provider.name`, else `gen_ai.system`; `model` = response model, else request model (`request_model` kept when different); `request_id` = span id; `response_id`, `tokens_in` / `tokens_out` (`input_tokens` / `output_tokens`, else `prompt_tokens` / `completion_tokens`), `finish_reasons`, `conversation_id` |
| GenAI `execute_tool` (also MCP client and server spans, which use it) | `mcp.call` + `mcp.result` | `server` = `server.address[:server.port]` for MCP spans (`mcp.method.name`, also kept as `mcp_method`), else `<service.name>:local`; `tool` = `gen_ai.tool.name`; `call_id` = `gen_ai.tool.call.id`, else the span id; `tool_type` |
| GenAI `invoke_agent`, `create_agent`, `invoke_workflow`, `plan`, steps, anything else | none | `gen_ai.agent.id` / `gen_ai.agent.name` name the agent of the descendants |
| OpenInference `LLM`, `EMBEDDING` | `llm.*` | `llm.provider` / `llm.system`, `llm.model_name` / `embedding.model_name`, `llm.token_count.*`, `llm.finish_reason`, `session.id` |
| OpenInference `TOOL` | `mcp.*` | `tool.name`, `tool_call.id`; arguments = `input.value`, result = `output.value` |
| OpenInference `AGENT`, `CHAIN`... | none | `agent.name` names the descendants |
| Vercel `ai.generateText.doGenerate`, `ai.streamText.doStream`, `ai.generateObject.doGenerate`, `ai.streamObject.doStream`, `ai.embed.doEmbed`, `ai.embedMany.doEmbed` | `llm.*` | `ai.model.provider`, `ai.response.model` / `ai.model.id`, `ai.usage.*Tokens`, `ai.response.finishReason` |
| Vercel `ai.toolCall` | `mcp.*` | `ai.toolCall.name`, `ai.toolCall.id`, `ai.toolCall.args` / `result` |
| Vercel `ai.generateText` and other wrappers | none | `ai.telemetry.functionId` names the descendants |

Common members: `via`, `convention`, `operation`, `trace_id`, `span_id`, `parent_span_id`, `started_at`, `ended_at`, `otel_scope` (`name`, `version`), `semconv`, `conversation_id`, `declared_agent_name`. Failures: when the span status is `ERROR`, the response or result carries `error` = `error.type`, else the `exception` event's `exception.type`, else `"error"`, and `error_message_sha256` of the status message. Labels are cut to 256 bytes, versions to 64, finish reasons to 16 entries of 64 bytes. Every member then goes through the `POST /v1/declared` validation (`declared::parse_event`): reserved members stripped, SPEC §3 number and string rules.

**Content and hashes.** Each table lists the content attributes (exact names, prefixes such as `llm.input_messages.`, prefix-suffix pairs for OpenInference embeddings) and content events (`gen_ai.content.prompt`, `gen_ai.user.message`, `gen_ai.choice`...) of the request, the response, the arguments and the result. The hashed value is the RFC 8785 canonical JSON of `{"attributes": {<key>: <value>...}, "events": [{"name": ..., "attributes": {...}}...]}` with the matching span attributes and the matching span events in span order; `AnyValue` is converted to JSON with integers beyond ±(2^53−1) and all doubles as strings (ECMAScript number form), bytes in base64 and key-value lists as objects. The Python SDK's `content_sha256(dict)` computes the same hash (the end-to-end test checks it). No content found: the hash of the empty string and `body_missing` / `args_missing` / `result_missing = true`. Nothing outside the tables is copied: span names, other attributes (user ids, URLs, `pydantic_ai.all_messages`...), exception messages and resource attributes other than `service.name` / `service.version` are dropped. Spans and attributes are never logged (only counts).

Real payloads showed framework-specific names, added to the tables: Pydantic AI puts tool arguments and results in `tool_arguments` / `tool_response`; OpenInference uses `llm.finish_reason`.

**Wrappers and retries.** When a model-call (tool-call) span has a model-call (tool-call) child, the child is the actual call (an SDK function around the provider request, the Vercel AI SDK `embeddings` root span around its per-request spans, an `execute_tool` span around an MCP client span): only the innermost one is recorded. Children end and are exported before their parents, so the receiver remembers, per token, the parents of recorded calls (bounded FIFO, `remembered_spans`) and skips them when they arrive. A span already recorded for the same token (exporter retry after a timeout) is skipped too. Keys include a hash of the token's agent id, so one token can never suppress another token's spans.

### Agent identity

The span's own agent attributes (`gen_ai.agent.id`, else `gen_ai.agent.name`; `agent.name`; `ai.telemetry.functionId`), else those of its nearest ancestor present in the same request (64 levels at most), else the resource `service.name`. Attribution stays the gateway token. Limit: an `invoke_agent` span exported after its children (long runs, `SimpleSpanProcessor`) cannot name them; the guide says so.

### Failure behaviour

- The exporter runs in the background of the application (OpenTelemetry SDK batch processor, bounded queue and timeout): a gateway that is down, slow or refusing the token never breaks or blocks the application. The end-to-end test runs the instrumented app against a refused token and an unreachable receiver and checks that it completes, quickly.
- In the gateway, malformed input never panics (property tests on random and mutated protobuf and JSON), a span with invalid ids is refused alone, a recording failure answers `503` so the exporter retries, and every outcome is counted (`otlp::Stats`).
- Strict mode (refusing the application's call when evidence cannot be recorded) does not apply: the receiver only sees spans after the fact. Teams that need it route model calls through the gateway's LLM proxy, which fails closed.

### Packaging

Ships inside `undenia-gateway` (binary, container image, Helm chart): no new package and no release workflow. `integrations/otel/` holds the end-to-end check, the fixture capture script and its locked Python environment (not published). New Rust dependency: `flate2` with the pure-Rust backend (`miniz_oxide`, `adler2`, `simd-adler32`: MIT / Apache-2.0 / Zlib).

## Security considerations

- New attack surface on the agent listener: decompression bombs (bounded reader and size limit), deep nesting (recursion limits), huge span counts (per-request limit and per-token span budget), CPU (bodies decoded and hashed in a blocking task under the global concurrency limit). Requests without a valid token are refused before the body is read.
- Clear text transits to the gateway when content capture is on. It lives only in memory during the request, is never written, logged or returned, and `otlp.content: reject` removes it entirely.
- A token holder can declare spans for any trace id or agent name: like every declared event, attribution is the token, and the claimed agent is only `declared_agent_id`.
- Memory of recorded spans is per token, so a token cannot hide another token's evidence by replaying its span ids.

## Alternatives

- **`opentelemetry-proto` crate**: generated types and serde JSON support, but its trace types require the `trace` feature, which pulls the OpenTelemetry SDK into the gateway. Declaring the ten messages read with `prost` (already a dependency) is smaller and is tested against real exporter payloads.
- **Separate service** (or a Collector processor/exporter in Go): it would need its own key and token handling and could not chain with the gateway's events. The receiver code is isolated in `gateway/src/otlp/` so a standalone mode can come later.
- **Hashing in the application (an SDK span processor)**: keeps clear text inside the process, but needs a package per language and changes code. It can complement the receiver later; the hashed form above is documented so such a processor can produce the same hashes.
- **Reading log events** (where some instrumentations put content): needs an OTLP logs receiver and log-to-span correlation; left for later.

## Validation

- Rust unit tests per mapping row (`gateway/src/otlp/tests.rs`), property tests: random and mutated OTLP never panics, every event is chainable, content placed anywhere (attributes, events, status message) never appears in clear.
- Integration test `gateway/tests/otlp.rs`: OTLP requests captured from OpenTelemetry Python (openai-v2, two convention modes), Pydantic AI, OpenInference and the Vercel AI SDK (both integrations) replayed through the real gateway, export verified intact; JSON and gzip; refusals; retries; `content: reject`.
- End-to-end `integrations/otel/e2e/run.py` (CI `integrations-otel.yml`, weekly canary on the latest OpenTelemetry releases).

## Open questions

- Should the receiver also accept OTLP logs, to read content that instrumentations emit as log events?
- Should `data.completeness = "best_effort"` be set on these events, since sampling and omitted spans can make the capture incomplete? Left unset for now, like other declared events.
- Phase 2b (fixtures from LangGraph, CrewAI, OpenAI Agents SDK, Strands, Microsoft Agent Framework) and phase 4 (feedback to the GenAI SIG on tool call ids and agent ids) remain open.
