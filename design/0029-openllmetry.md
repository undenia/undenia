# 0029 — OpenLLMetry (Traceloop): OpenTelemetry setup

- Status: Accepted
- Authors: The Undenia Authors
- Discussion: #77 (connector roadmap RFC #19); depends on the OpenTelemetry receiver (#51, design 0002)

## Summary

OpenLLMetry (the Traceloop SDK, `traceloop-sdk`, and its `opentelemetry-instrumentation-*` packages) already describes the model calls of dozens of libraries with OpenTelemetry spans, and the tool calls of the functions decorated with `@tool`. The connector is therefore a **verified setup**, not a package: `Traceloop.init()` with an explicit OTLP/HTTP span exporter pointed at `undenia-gateway`'s receiver (`POST /v1/otlp/traces`, design 0002), which turns the spans into declared `llm.*` / `mcp.*` events, chained and signed by the gateway, with content hashed at reception. This design records what OpenLLMetry's OpenAI, Anthropic, LangChain / LangGraph and MCP instrumentations emit (captured with the receiver's harness, `gateway/tests/otlp/capture/`), checks every field the receiver maps, settles the setup, and lists the receiver gaps with a proposed mapping.

## Motivation

Teams that already instrument their LLM libraries with OpenLLMetry want their agents' calls as evidence without changing how they work. OpenLLMetry is a free source of GenAI spans for many libraries. What was missing: a tested setup (Traceloop's `api_endpoint` does not fit the receiver's path), proof of what is and is not mapped per instrumentation, and the gaps.

## Design

### Settled questions (#77)

| Question | Answer |
| --- | --- |
| Releases | Latest **0.64.2** (22 December 2026, locked; every OpenLLMetry package shares the version). Oldest supported **0.56.1** (30 March 2026): the first release whose `@tool` spans carry `gen_ai.tool.name` (before, the receiver does not recognize them as tool calls). Supported range `traceloop-sdk>=0.56.1,<1`. **Releases before 0.64.1 import `LogExporter`, removed in `opentelemetry-sdk` 1.46.0** (4 December 2026): they crash at import with the current SDK, so they need `opentelemetry-sdk<1.46` (the lowest CI job pins 1.45.1); they also import `httpx` without depending on it. |
| Older semconv attribute names | OpenLLMetry moved to the current GenAI conventions in **0.55.0** for the OpenAI instrumentation: `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.input.messages` / `gen_ai.output.messages` / `gen_ai.system_instructions` / `gen_ai.tool.definitions` (JSON attributes), `gen_ai.usage.input_tokens` / `output_tokens`. **Before 0.55** (captured with 0.53.4): `llm.request.type=chat`, `gen_ai.system`, flattened `gen_ai.prompt.N.{role,content,tool_calls...}`, `gen_ai.completion.N.*`, `llm.request.functions.N.*`, `llm.usage.total_tokens`, `llm.is_streaming`. The receiver's GenAI table already reads both (`llm.request.type` classification and prefix patterns, design 0002); tested by replaying the 0.53.4 capture with every hash recomputed. `use_attributes=False` (content as OTel log events through an event logger that `Traceloop.init()` does not set up) is not supported: the guide says to keep the default. |
| Agent identity | `service.name` = `app_name` (`via`, `server = <service>:local`, fallback agent). The documented `@agent(name=...)` decorator: Traceloop's span processor copies `gen_ai.agent.name` onto **every** span started in its context (model calls, tool calls, and even spans of other libraries such as the MCP SDK's), so the receiver names the agent on each call whatever the export batching. LangGraph agents are named by the LangChain instrumentation on their workflow span (their run id is ignored, see gap 3). |
| Endpoint | `Traceloop.init(api_endpoint=X)` exports to `X/v1/traces` (unless X already ends with `/v1/traces`), and sends metrics to `X/v1/metrics` and (when enabled) logs to `X/v1/logs`. The receiver is at `/v1/otlp/traces`, and since at `/v1/otlp/v1/traces` too (gap 5). **Settled:** pass `exporter=OTLPSpanExporter()` (standard `OTEL_EXPORTER_OTLP_TRACES_*` variables, token in the `Authorization` header). With a custom exporter Traceloop also turns its metrics exporter off and does not start its logs exporter. `api_endpoint="grpc://..."` with the gateway's gRPC listener would also work; not documented (one way is enough). |
| Anonymous telemetry | None in the supported releases (Traceloop removed it; `telemetry_enabled` is ignored). The captures still set `TRACELOOP_TELEMETRY=false`. |

### Captured spans (fixtures)

Captured with the receiver's harness (`gateway/tests/otlp/capture/`, group `openllmetry`, `capture.py --group openllmetry`) into `gateway/tests/fixtures/otlp/openllmetry-*`, scrubbed (placeholder content only). Each app (`apps/openllmetry_*_app.py`, setup in `apps/_traceloop.py`) runs four cases inside `@agent(name="invoice_agent")` against the harness's fake provider, which now also answers the Anthropic Messages API (plain and streamed) and fails the model `gpt-e2e-fail` with a 400: a model call asking for `lookup_invoice`, the tool call and the answer; the same streamed; a failed model call; a failed tool call.

| Capture | Instrumentation (0.64.2 unless noted) | Model-call spans | Tool spans |
| --- | --- | --- | --- |
| `openllmetry-openai` | OpenAI client + `@tool` | `openai.chat`: operation, provider, request and response model, response id, finish reasons, tokens, content as JSON attributes; streamed: `gen_ai.is_streaming`, one `gen_ai.content.completion.chunk` event per chunk (no attributes) | `lookup_invoice.tool` (scope `traceloop.tracer`): `traceloop.span.kind=tool`, `traceloop.entity.name`, `gen_ai.tool.name`, input/output in `traceloop.entity.input` / `output` |
| `openllmetry-openai-0.56` | the same, 0.56.1 | same attributes | same |
| `openllmetry-openai-legacy` | the same, 0.53.4 | flattened attributes (see above) | no `gen_ai.tool.name` |
| `openllmetry-anthropic` | Anthropic client + `@tool` | `anthropic.chat`: as OpenAI plus cache token counts | as OpenAI |
| `openllmetry-langchain` | LangGraph `create_react_agent` + LangChain instrumentation | `ChatOpenAI.chat` (the OpenAI instrumentation's spans are suppressed under LangChain); streamed calls have no response id | `execute_tool lookup_invoice`: `gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`, `gen_ai.tool.call.arguments` / `result` (the whole callback payload as JSON), the model's call id only in `traceloop.association.properties.lc_tool_call_id` |
| `openllmetry-mcp` | MCP client (mcp 1.30, stdio) + OpenAI | `openai.chat` | `lookup_invoice.tool` (scope `opentelemetry.instrumentation.mcp.instrumentation`): `traceloop.span.kind=tool`, `traceloop.entity.name`, input/output, no `gen_ai.tool.name`; `initialize.mcp`, `tools/list.mcp`, `ResponseStreamWriter` spans |
| `openllmetry-mcp2` | the same with mcp 2.4 | `openai.chat` | none from OpenLLMetry (its instrumentor fails to start: `streamablehttp_client` and `mcp.shared.session` no longer exist); the MCP SDK's own client spans `MCP send tools/call lookup_invoice` (scope `mcp-python-sdk`, `mcp.method.name`, tool name in the span name only) |

Workflow, agent and task spans (`@agent`, `@workflow`, LangGraph nodes) carry `traceloop.entity.input` / `output` too: they are context and dropped.

### Mapping checks

- `integrations/openllmetry/tests/test_fixtures.py`: per capture, every attribute the GenAI table reads (operation or `llm.request.type`, provider, models, response id, tokens, finish reasons, agent, tool name, content of each part, error sources), and the gaps pinned (so a release that changes them fails the tests).
- `integrations/openllmetry/tests/test_gateway.py`: replays every capture through a real gateway (one token per capture): events per kind, `via`, `server`, `call_id`, `error` / `body_missing`, claimed agent, and every `body_sha256` / `args_sha256` / `result_sha256` equal to the documented hash recomputed from the fixture's own attributes (`tests/spans.py`); both verifiers `intact`.
- `gateway/tests/otlp_openllmetry.rs`: the same replay in the gateway's Rust suite (counts, attribution, agent, failure fields, tool content), so a receiver change shows its effect on OpenLLMetry.

| Capture | Undenia events | Result |
| --- | --- | --- |
| OpenAI 0.64 / 0.56, Anthropic | 7 model calls (1 failed: `error`, `error_message_sha256`, `body_missing`), 3 tool calls (1 failed) | model calls fully mapped; tool calls mapped with hashes; agent `invoice_agent` |
| OpenAI 0.53 | 7 model calls, 3 tool calls | model calls fully mapped (flattened attributes); tool calls named by `traceloop.entity.name` (outside the supported range) |
| LangChain | 6 model calls, 3 tool calls with hashes | mapped; `declared_agent_id` = the graph's name; `call_id` = the model's tool call id |
| MCP (mcp 1.x and 2.x) | 7 model calls, 3 tool calls | mapped; without hashes on mcp 2.x (the MCP SDK's own spans have no content) |

### Gaps

Receiver gaps found by this story, all closed since (gap 5 by the alias route, the others by #159 with the mappings below). A native MCP SDK span is recorded only when it carries the agent's name (`@agent`), and yields to another tool span around it in the same export.

1. **`@tool` content in `traceloop.entity.input` / `traceloop.entity.output`.** The tool call was recorded with `args_missing` / `result_missing`. Mapping: in the GenAI table, read `traceloop.entity.input` as arguments and `traceloop.entity.output` as result **on tool-call spans only** (`args.attrs` / `result.attrs` fallbacks after the existing keys, so LangChain's `gen_ai.tool.call.arguments` keeps priority and no other framework's hash changes), and add both keys to `is_content_key` so `otlp.content: reject` refuses them (they were dropped, not refused, also on workflow/task spans; `gen_ai.task.input` / `gen_ai.task.output` of LangGraph task spans likewise).
2. **MCP tool spans not recognized.** OpenLLMetry's MCP spans have `traceloop.span.kind=tool` and `traceloop.entity.name` but no `gen_ai.tool.name`; on mcp 2.x only the MCP SDK's client spans remain (`mcp.method.name=tools/call`, tool in the span name). Mapping: (a) classify a span with `traceloop.span.kind=tool` as a tool call, tool name from `gen_ai.tool.name` else `traceloop.entity.name` (this also covers `@tool` before 0.56); (b) classify `mcp.method.name=tools/call` spans as tool calls, tool name from `gen_ai.tool.name` else the span name after `tools/call ` (MCP semantic conventions: `{mcp.method.name} {target}`); a failed call is the error status (`error.type=tool_error`). With gap 1's mapping the MCP spans get hashed arguments and results; `server` stays `<service.name>:local` for want of a server attribute (OpenLLMetry records none), so the documentation recommends the gateway's MCP proxy for MCP evidence.
3. **LangGraph's `gen_ai.agent.id` is a run id.** The LangChain instrumentation writes the run's id (a new UUIDv7 per run, equal to its tasks' `gen_ai.task.parent.id`) as `gen_ai.agent.id` on the workflow span. Mapping: for scope `opentelemetry.instrumentation.langchain`, ignore `gen_ai.agent.id` and take `gen_ai.agent.name` as the claimed agent (as `scope_agent_name` does for Pydantic AI).
4. **No tool call id.** `@tool` spans have none (the decorator does not know it); LangChain puts the model's id in `traceloop.association.properties.lc_tool_call_id`, read as a `tool_call_id` fallback.
5. **Path.** Traceloop's `api_endpoint` appends `/v1/traces`. The alias route `POST /v1/otlp/v1/traces` so `Traceloop.init(api_endpoint="https://gateway/v1/otlp", headers=...)` reaches the receiver (metrics are accepted and dropped). `exporter=` stays what the guide documents.

OpenLLMetry and library behaviour (documented, tested):

6. **Anthropic library 1.14+ emits its own spans** (scope `com.anthropic.sdk.python`, no content) beside OpenLLMetry's: every call would be recorded twice (one without content). The guide sets `ANTHROPIC_OPEN_TELEMETRY=false` (or `open_telemetry=False`); the capture uses it.
7. **Anthropic streaming over-counts by one output token** (OpenLLMetry adds `message_start`'s token to the total); pinned by the fixture tests.
8. **MCP instrumentation does not start on mcp 2.x** (gap 2).
9. **`@tool` before 0.56.1 has no `gen_ai.tool.name`** and releases before 0.64.1 need `opentelemetry-sdk<1.46` (see Releases).
10. **JavaScript** (`@traceloop/node-server-sdk`) is not captured in this story: same conventions, same receiver tables; follow-up if users ask.
11. **Bedrock and LlamaIndex** (named in #77) are not captured: Bedrock needs a fake AWS endpoint and SigV4 signing; LlamaIndex has its own connector (`integrations/llamaindex`). Their model-call spans use the same OpenLLMetry span shape as the instrumentations captured here.

### Setup (what the guide documents)

```python
Traceloop.init(app_name="invoice-service", exporter=OTLPSpanExporter())

@agent(name="invoice_agent")
def answer(question: str) -> str: ...
```

with `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces`, `OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token>"`, gzip and a 5 s timeout, and `ANTHROPIC_OPEN_TELEMETRY=false` for Anthropic 1.14+. Content capture stays on (`TRACELOOP_TRACE_CONTENT`, default true) so the gateway can hash it; `TRACELOOP_TRACE_CONTENT=false` is the documented option when content must not leave the process (calls recorded with `*_missing`).

### Packaging

No package. `integrations/openllmetry/` holds the example (`examples/invoice_agent.py`), the four-case app (`e2e/app.py`), the tests and the end-to-end check; its Python project is private (`package = false`) and only pins what the tests run with. The other instrumentations are captured by the receiver's harness, which installs them in throw-away environments (`uv run --with`), so they stay out of the repository's lock files. No release workflow. A Docker Compose example was not added: the setup is three environment variables and one `Traceloop.init()` call, and the end-to-end check runs the example against a real gateway in CI.

### Trust model

Unchanged from design 0002. The application declares; the gateway attributes every event to the token, keeps the agent named by the spans as `declared_agent_id` / `declared_agent_name`, writes `via = {service.name, service.version}` and never trusts `source` from a client. The application can omit or invent spans; it cannot alter what is chained. Content travels in clear (over TLS) to the gateway, which hashes it at reception and drops it. For evidence signed by construction the model calls also go through the gateway's LLM proxy (the end-to-end check does both), and the gateway's "Prevent bypass" section covers calls that skip the exporter.

### Failure behaviour

Spans leave from Traceloop's batch processor (background thread, bounded queue). A gateway that is slow (3 s per request), refusing the token (401), failing (500, 503), down, and a full queue never break or slow the app: `tests/test_failure_isolation.py` times the app against a healthy baseline; `e2e/run.py` runs it with a refused token and with the gateway down. An exporter that raises is isolated by the SDK (`test_a_broken_exporter_never_breaks_the_agent`).

## Security considerations

- Content reaches the gateway in clear inside TLS; nothing is stored or logged in clear. Tested: a Hypothesis property test generates prompts, system prompts, answers, tool arguments and results, runs the app with real OpenLLMetry instrumentation exporting to a real gateway, and checks that none appears in the export, raw or JSON-escaped; the end-to-end check does the same with fixed marks, the provider key and the gateway token; the fixture replays check the placeholders and error messages.
- Exception messages (which can hold content: the failed tool's message is a canary) are not copied: only the exception type and `error_message_sha256`.
- The gateway token goes in the `Authorization` header (`OTEL_EXPORTER_OTLP_TRACES_HEADERS`), never in the URL; Traceloop's `api_endpoint` (which some teams put credentials in) is not used.
- `traceloop.entity.input` / `output` hold content: hashed on tool spans, dropped elsewhere, refused with `otlp.content: reject`.
- Fixtures hold only placeholder content (scrubber check in CI; tested: no canary, key, path or host name).

## Alternatives

- **A span processor package** (rewriting `traceloop.entity.*` into `gen_ai.tool.call.*` in-process before export): fixes gaps 1–2 for Python only and adds a dependency for every user. Rejected; the receiver fix (gap 1–2) helps every language and every existing exporter, including OpenTelemetry Collectors.
- **Recommending the native Anthropic spans instead of OpenLLMetry's** for Anthropic: they carry no content unless content mode is turned on, and no tool spans. Rejected for this setup; noted in the guide as the reason to turn them off.
- **`api_endpoint` with a gateway alias route** (gap 5): nicer one-liner, but it also turns on Traceloop's metrics exporter.

## Validation

- Mapping checks on the seven captures; Python and Rust replays through a real gateway with both verifiers; in-process tests of the app and the example (no network, no key); failure isolation; live run through a real gateway with hashes recomputed from the live spans; property test of no leak. Coverage 97 % of the example and app code. ruff, mypy strict clean; actionlint clean.
- `e2e/run.py`: model calls through the gateway's LLM proxy, spans to its receiver, the app and the example, refused and unreachable gateway; export verified with `undenia-verify` and `undenia-verify-py`. Run locally with 0.64.2 (locked) and 0.56.1 + openai 1.60.0 (lowest).
- CI `integrations-openllmetry.yml`: lowest (0.56.1), locked, latest; end-to-end on all three; weekly re-capture of every instrumentation with its latest releases compared with the committed attribute sets; an issue opened when the weekly run fails.

## Open questions

- Phase 4 (community: a pointer from OpenLLMetry's docs) is for a maintainer once the page is live.
