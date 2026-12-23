# 0021 — Microsoft Agent Framework connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #63 (connector roadmap RFC #19); depends on the OpenTelemetry receiver (#51, design 0002)

## Summary

Microsoft Agent Framework already describes every model call and every tool call with OpenTelemetry spans that follow the GenAI semantic conventions, in Python (`agent-framework-core`) and in .NET (`Microsoft.Agents.AI`). The connector is therefore a **verified setup**, not a new mapping: the application exports its spans with the standard OTLP/HTTP exporter to `undenia-gateway`'s receiver (`POST /v1/otlp/traces`, design 0002), which turns them into declared `llm.*` / `mcp.*` events, chained and signed by the gateway, with content hashed at reception. This design records what Agent Framework emits in the supported range, checks every field the receiver maps, documents the settings that decide whether content (and so hashes) reaches the gateway, and adds a thin optional Python helper, `undenia-agent-framework`, because spans lack one essential thing: the agent identity on model and tool spans.

## Motivation

Teams building agents with Microsoft Agent Framework want to prove afterwards what their agents did without changing how they work. Agent Framework's OpenTelemetry instrumentation is built in and commonly wired to Azure Monitor or Aspire. What was missing is a tested setup towards Undenia, the guarantee that nothing essential is lost across releases, and the list of traps (content off by default, a header form Agent Framework does not decode, a semconv switch that silently drops all content).

## Design

### Settled questions (#63)

| Question | Answer |
| --- | --- |
| Releases | Python: latest **1.29.0** (`agent-framework-core`, 18 December 2026, with `agent-framework-openai` 1.19.1); oldest supported **1.0.0** (2 April 2026, first GA release). Supported range `agent-framework-core>=1.0,<2`. Agent Framework 1.0 needs `opentelemetry-api>=1.39`, which is the lowest OpenTelemetry tested. .NET: `Microsoft.Agents.AI` **1.29.0** with `Microsoft.Extensions.AI` 11.0.1 and OpenTelemetry .NET 1.22.0 (net10.0; the 11.x Microsoft.Extensions packages fail at runtime on net9.0). |
| Which semconv version, tool call results? | Agent Framework writes the GenAI attributes of the conventions **above v1.36** ("latest experimental": `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.provider.name`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`) under its scope `agent_framework` (Python; .NET: the `sourceName` given to `UseOpenTelemetry`), **without a schema URL**. From Python 1.15, `OTEL_SEMCONV_STABILITY_OPT_IN` is honoured: unset means latest (Agent Framework's own default, unlike upstream OpenTelemetry), but set without `gen_ai_latest_experimental` it falls back to the v1.36 baseline: messages become OTLP log events (`gen_ai.user.message`, `gen_ai.choice`...), `gen_ai.system` replaces `gen_ai.provider.name`, and tool arguments and results are not emitted at all. **Tool results are emitted** in the latest conventions (`gen_ai.tool.call.result`) and become `result_sha256`, in Python and .NET. |
| Content capture on by default? | **No**, in every release: `enable_sensitive_data` / `ENABLE_SENSITIVE_DATA` (Python), `EnableSensitiveData` (.NET) are off. Without it the spans carry identifiers, tokens and outcomes but no messages, arguments or results. Also, Python 1.0 to 1.5 has instrumentation itself **off** by default (`ENABLE_INSTRUMENTATION`); 1.6 and later have it on. |

### Captured spans (fixtures)

`e2e/app.py` runs one agent (`invoice_agent`, id `invoice-agent-1`) with two tools through five cases: a model call that asks for a tool, the tool call and the answer (`OpenAIChatClient`, Responses API); the same streamed; a failed model call (429); a failed tool call (the tool raises; Agent Framework returns an error to the model, which answers); the tool case with `OpenAIChatCompletionClient`. `fixtures/capture.py` reuses the receiver's capture harness (`gateway/tests/otlp/capture/`: its scrubber and attribute summary, unchanged) and writes one OTLP request per case for Python 1.0.0 (OpenTelemetry 1.39), 1.29.0, 1.29.0 with the baseline conventions, and the .NET app of `dotnet/` (`tests/fixtures-dotnet/1.29.0`). The receiver's own `gateway/tests/fixtures/otlp/agent-framework` (#123, one tool run) stays as is. What they show:

| Span | Python 1.0.0 | Python 1.29.0 | .NET 1.29.0 |
| --- | --- | --- | --- |
| model call | `chat <model>`, operation `chat`, provider `openai`, request/response model, tokens, response id, conversation id (Responses), input and output messages; instructions as a `system` message; no finish reasons | same + `gen_ai.system_instructions`, finish reasons, cache/reasoning tokens | same as 1.29 + `gen_ai.tool.definitions`, `gen_ai.request.stream` |
| tool call | `execute_tool <tool>`, `gen_ai.tool.call.id` (the model's id), arguments, result | same | same (result JSON-encoded) |
| agent | `invoke_agent <name>`, `gen_ai.agent.id`, `gen_ai.agent.name`, provider `microsoft.agent_framework`, run totals | same | `invoke_agent <name>(<id>)`, provider `openai` |
| failed model call | ERROR, `error.type` `ChatClientException`, `exception` event, **input messages present** | same | `System.ClientModel.ClientResultException`, no event |
| failed tool call | ERROR, `error.type` `RuntimeError`, `exception` event, no result | same | `System.InvalidOperationException`, result `"null"` |
| streamed run | **spans without a parent** | children of the agent span | children of the agent span |
| scope version | `0.0.0` | `1.29.0` | empty |

Bisected on the Python releases: instrumentation on by default from **1.6.0**; `OTEL_SEMCONV_STABILITY_OPT_IN` honoured from **1.15.0**; streamed runs parented from **1.2.2**.

### Mapping checks

`tests/test_fixtures.py` checks, on each capture, every attribute the receiver's GenAI table reads (`gateway/src/otlp/tables.rs`): operation, provider, model, tokens, response id, finish reasons, conversation id, tool name, call id (and that it is one the model asked for), the request, response, argument and result content attributes, error sources, agent identity only on agent spans, parentage, and that the baseline capture holds no content attribute. `tests/test_gateway.py` and `tests/test_dotnet.py` replay the fixtures through a real gateway and assert: nine model calls and four tool calls per capture; `body_sha256` / `args_sha256` / `result_sha256` equal to the documented hash computed from the fixture's own attribute values; `error` on the failed calls, `body_missing` on the failed call's response only (Agent Framework keeps the request content), `result_missing` on the failed tool call (Python); tokens, response ids, finish reasons; `declared_agent_id` = `invoice-agent-1` and `declared_agent_name` = `invoice_agent`; `*_missing` everywhere in the baseline capture; nothing in clear; export intact with both verifiers.

| Agent Framework span | Undenia events | Result |
| --- | --- | --- |
| `chat <model>` | `llm.request` + `llm.response` | mapped; streamed calls, Responses and Chat Completions clients identical |
| `execute_tool <tool>` | `mcp.call` + `mcp.result`, `server` = `<service.name>:local` | mapped; call ids join the model response |
| `invoke_agent <agent>` | none (context) | names the agent of its descendants in the same request (gap 1) |

No receiver change is needed for the Python spans. Gaps found:

1. **Agent identity only on the agent span.** `invoke_agent` ends, and is exported, last. When a run spans more than one export batch (5 s by default), its model and tool spans reach the gateway first and their claimed agent falls back to `service.name` (shown live by `test_long_runs_keep_their_agent_only_with_the_helper[False]` and the end-to-end run). The receiver cannot fix it (the parent is not known yet). Fixed by the helper in Python; documented for .NET.
2. **Streamed runs in Python 1.0.0 to 1.2.1** have unparented spans: nothing links their calls to the agent, even with the helper. Framework bug, fixed in 1.2.2; documented.
3. **`configure_otel_providers()` does not decode `%20`** in `OTEL_EXPORTER_OTLP_*_HEADERS` (it parses them itself), unlike the OpenTelemetry SDK; the documented `Authorization=Bearer%20<token>` form is then refused by the gateway (401). The guide uses a plain space, which both parsers accept; the end-to-end check runs the `%20` form and asserts the app is not broken and nothing is recorded. Worth reporting upstream (phase 4, maintainer).
4. **Baseline conventions** (Python 1.15+, `OTEL_SEMCONV_STABILITY_OPT_IN` without `gen_ai_latest_experimental`): no content on spans, tool arguments and results not emitted. Checked by the baseline fixtures. With a logs exporter to `/v1/otlp/logs`, the receiver can fold the message log events into `body_sha256` once the token has sent logs (its hold rule), but the first spans of a process usually arrive first, and tool content never exists. The helper forces the latest conventions for Agent Framework only.
5. **.NET: a failed tool call carries `gen_ai.tool.call.result = "null"`**: its `mcp.result` gets the hash of `"null"` instead of `result_missing` (`error` is set). Minor; possible receiver follow-up (treat a literal `null` result on an ERROR tool span as missing).
6. **.NET OTLP exporter** (`AddOtlpExporter()`, 1.22) ignores `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` / `_HEADERS` and appends `/v1/traces` to `OTEL_EXPORTER_OTLP_ENDPOINT`: the endpoint and token header are set in code. Documented.
7. `server.address` holds a URL in Python (design 0002 already lists it); not copied.

### The helper package

`undenia-agent-framework` exists for gap 1, to make the content settings (sensitive data, latest conventions, instrumentation on in 1.0 to 1.5) one call, and to avoid gap 3. It adds no mapping and never touches content.

- `AgentIdentityProcessor` (an OpenTelemetry `SpanProcessor`): when a span starts inside another span it has seen, and has no agent identity of its own, it gets the `gen_ai.agent.id` / `gen_ai.agent.name` of that enclosing span, read **live**: Agent Framework starts its spans first and sets their attributes right after, so the enclosing span's identity is known by the time its children start. `invoke_agent` spans are skipped (a nested agent names itself, and an id is never paired with another agent's name). Open spans are remembered (bounded, 10,000, oldest dropped) and forgotten when they end. Exceptions are counted, never raised.
- `enable_agent_framework(sensitive_data=True, latest_conventions=True)`: `enable_instrumentation(enable_sensitive_data=...)`, and, on 1.15+, adds `gen_ai_latest_experimental` to Agent Framework's own `otel_semconv_stability_opt_in` setting when it is set without it (the environment, and so other instrumentations, are untouched).
- `instrument(endpoint, token, ...)`: Agent Framework writes to the **global** tracer provider, so the helper joins it when it is an SDK provider (set by `configure_otel_providers()`, `configure_azure_monitor()` or the application), or creates one (resource `service.name` / `service.version`, `ParentBased(ALWAYS_ON)`) and sets it as global; `tracer_provider=` attaches to a given provider without touching the global one. It adds the processor and a `BatchSpanProcessor` (bounded queue, 2048 by default) around a `CountingExporter` around the OTLP/HTTP exporter (gzip, `Authorization: Bearer`, timeout 5 s, `UNDENIA_CA_FILE`, mTLS files), then calls `enable_agent_framework()`. Configuration errors raise `ValueError` at startup (no endpoint or token, credentials or a query in the URL, plain `http` to a non-loopback host unless `allow_insecure_http`, a multi-line token). Nothing raises afterwards.
- Dependencies: `agent-framework-core>=1.0,<2`, `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http` `>=1.39,<2`. Python 3.11+ (as Agent Framework).
- Distribution: PyPI (`undenia-agent-framework`, trusted publishing, tag `integration-microsoft-agent-framework-v*`). The documentation also shows the setup without the package. No .NET package: .NET spans are parented in streamed runs too, and a .NET `BaseProcessor<Activity>` doing the same copy is a possible follow-up if users ask.

### Trust model

Unchanged from design 0002. The application declares; the gateway attributes every event to the token, keeps the agent named by the spans as `declared_agent_id` / `declared_agent_name`, writes `via = {service.name, service.version}` and never trusts `source` from a client. The application can omit or invent spans; it cannot alter what is chained. Content travels in clear (over TLS) to the gateway, which hashes it at reception and drops it; teams that refuse that set `otlp.content: reject` and leave sensitive data off. The helper only adds agent-identity attributes the application could set anyway. For evidence signed by construction the model calls also go through the gateway's LLM proxy (the end-to-end test and the .NET live test do both).

### Failure behaviour

Spans leave from the batch processor's thread. A gateway that is down, slow (3 s per request), refusing the token (401) or failing (500, 503), and a full queue, never break or slow the agent (`tests/test_failure_isolation.py`, timed against a baseline; `e2e/run.py` with the gateway down, a refused token and a `Bearer%20` header, for the three Python setups; `tests/test_dotnet.py` with a refused token). Export failures are counted in `stats()`.

## Security considerations

- Content reaches the gateway in clear inside TLS; nothing is stored or logged in clear (test: the property test generates arbitrary prompts, instructions, tool arguments, results and answers, runs a real Agent Framework agent through a real gateway and checks that none appears in the export, raw or JSON-escaped; the end-to-end check does the same with fixed canaries, the provider key and the gateway token; the .NET live test too).
- The gateway token goes in a header, never in the URL; the helper refuses URLs with credentials or queries, and plain `http` off loopback.
- Agent Framework warns that sensitive data should not be enabled in production because backends store it; the gateway stores only hashes, but the content does cross the network to it: the guide says so and gives the `reject` alternative.
- Fixtures hold only canaries replaced by `MARK` (the harness scrubber re-checks every request; tests: no key, token, `Bearer`, local path or stack trace).

## Alternatives

- **A native connector declaring through the Python SDK** (Agent Framework middleware), as for LiteLLM: would hash in-process, but duplicates what the receiver already does, would need a .NET twin, and Agent Framework's instrumentation is what teams already run. Rejected; may be reconsidered if content must never leave the process even in TLS.
- **Fixing gap 1 in the receiver** (holding model and tool spans until their agent span arrives): unbounded waits for long runs and nested agents; the helper fixes it at the source. Rejected.
- **No helper at all**: gap 1 would remain, and three settings would have to be right by hand. The helper is under 500 lines and optional.

## Validation

- Unit tests of the helper (processor, exporter, setup), mapping checks on the fixtures, integration tests with a real Agent Framework and the fake provider (no network, no key), failure isolation, gateway replay of the fixtures with both verifiers, live long-run agent naming with and without the helper, property test of no leak. Coverage 99 %.
- `e2e/run.py`: model calls through the gateway's LLM proxy, spans to its receiver, three setups (`configure_otel_providers()`, a hand-made SDK setup, the helper), the two examples, refused, `%20` and unreachable gateway; export verified with `undenia-verify` and `undenia-verify-py`. Run locally with Agent Framework 1.29.0 (OpenTelemetry 1.46) and 1.0.0 (OpenTelemetry 1.39).
- .NET: `dotnet/` app built with the .NET 10 SDK (locked NuGet packages), fixtures checked and replayed, live run through the gateway (`tests/test_dotnet.py`).
- CI `integrations-microsoft-agent-framework.yml`: lowest (1.0.0 + OpenTelemetry 1.39), locked, latest; end-to-end on all three; .NET locked and latest; weekly canary that opens an issue.

## Open questions

- Gap 5 receiver follow-up: treat a literal `"null"` tool result on an ERROR span as missing?
- A .NET helper (activity processor copying the agent identity), if .NET users report long runs?
- Phase 4 (community), for a maintainer once the page is live: ask in Agent Framework's GitHub Discussions about a link in their observability docs, and report gap 3 (`%20` not decoded); gap 2 is already fixed upstream.
