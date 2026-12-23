# 0022 — Strands Agents (AWS): OpenTelemetry setup

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #65 (connector roadmap RFC #19); depends on the OpenTelemetry receiver (#51, design 0002)

## Summary

Strands Agents (AWS), in Python (`strands-agents`) and TypeScript (`@strands-agents/sdk`), already describes every model call and every tool call with OpenTelemetry spans that follow the GenAI semantic conventions. The connector is therefore a **verified setup**, not a package: the application exports Strands' spans with the standard OTLP/HTTP exporter to `undenia-gateway`'s receiver (`POST /v1/otlp/traces`, design 0002), which turns them into declared `llm.*` / `mcp.*` events, chained and signed by the gateway, with content hashed at reception. This design records what Strands emits across its supported releases, checks every field the receiver maps, and settles the setup: Strands' own telemetry call plus `trace_attributes` that name the agent on every span. No helper package is needed.

## Motivation

Teams building agents with Strands want to prove afterwards what their agents did without changing how they work. Strands' telemetry is built in and records content by default. What was missing is a tested setup, the guarantee that nothing essential is lost or slowed across releases, and the list of gaps.

## Design

### Settled questions (#65)

| Question | Answer |
| --- | --- |
| Releases | **Python**: latest **1.70.0** (15 December 2026, locked); oldest supported **1.36.0** (8 April 2026). Supported range `strands-agents>=1.36,<2`. Releases before 1.36 call `tracer_provider.force_flush()` in the agent's thread after **every** span end (`Tracer._end_span`): with a slow or unreachable gateway each span holds the agent up to the export timeout (measured with 1.19.0: a run of 0.75 s took 40 s against a gateway answering in 3 s). That breaks the "never slows the host" requirement, so 1.36 is the floor. **TypeScript**: latest **1.29.0** (15 December 2026, locked); oldest supported **1.20.0** (8 October 2026), the first release that copies `traceAttributes` to model and tool spans (`^1.20.0`). Node.js 22.18+ (the examples are TypeScript run directly by Node). |
| Which semconv version, tool call results? | No schema URL on any scope (`data.semconv` stays unset); the scope is `strands.telemetry.tracer` (Python) or the service name (TypeScript), without version. **Default mode** is the pre-1.37 style: `gen_ai.system`, both `gen_ai.usage.prompt_tokens` and `input_tokens`, content as span events (`gen_ai.system.message`, `gen_ai.user.message`, `gen_ai.assistant.message`, `gen_ai.tool.message`, `gen_ai.choice`). **`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`** gives semconv 1.37+: `gen_ai.provider.name`, `gen_ai.system_instructions`, content in `gen_ai.client.inference.operation.details` events (`gen_ai.input.messages` / `gen_ai.output.messages`), and on tool spans `gen_ai.tool.call.arguments` / `gen_ai.tool.call.result` attributes (Python from 1.51.0; TypeScript in every supported release). **Tool results are emitted** in both modes: `gen_ai.choice` event of the `execute_tool` span (default), `gen_ai.tool.call.result` (latest), except for a failed tool call in latest mode (status error only). |
| Content capture on by default? | **Yes**, always, in both languages: there is no switch to turn it off. Python 1.47+ has an opt-in redaction (`gen_ai_unredacted_attributes=<list>` in `OTEL_SEMCONV_STABILITY_OPT_IN`) that replaces content with `[REDACTED]`: the gateway would then hash the placeholder. The guide says not to use it for spans sent to Undenia (use `otlp.content: reject` on the gateway when content must not leave the process). |

### Captured spans (fixtures)

`e2e/app.py` (Python) and `typescript/app.ts` run one agent (`invoice_agent`) through four cases against a fake OpenAI-compatible provider on loopback: a model call that asks for a tool, the tool call and the answer (non-streamed request where the release supports `stream=False`); the same through `stream_async` / `stream`; a failed model call (400); a failed tool call (the tool raises; Strands hands the error back to the model, which answers). `fixtures/capture.py` captures one OTLP request per span (simple processor, so every call reaches the receiver without its run span, as calls of a long run do) for Python 1.36.0 and 1.70.0 and TypeScript 1.20.0 and 1.29.0, in both convention modes, and scrubs them with the receiver harness's scrubber (`gateway/tests/otlp/capture/scrub.py`) into `integrations/strands/tests/fixtures/` (eight captures, placeholder content). The Python fixtures of #123 (`gateway/tests/fixtures/otlp/strands*`) cover the happy path only; these add the failures, the streamed call, TypeScript and the lowest releases.

| Span | Python | TypeScript |
| --- | --- | --- |
| model call | `chat`, `gen_ai.operation.name=chat`, `gen_ai.request.model`, tokens, `gen_ai.response.finish_reasons` (1.70), content; no response id or response model | same; `gen_ai.system` / `provider.name` = the **service name** |
| tool call | `execute_tool <tool>`, `gen_ai.tool.name`, **`gen_ai.tool.call.id`** (the model's id), `gen_ai.tool.status`, content | same |
| loop cycle | `execute_event_loop_cycle` | `execute_agent_loop_cycle` |
| run | `invoke_agent <name>`, `gen_ai.agent.name`, run totals of usage | same, plus `gen_ai.agent.id` (the `Agent` id) |
| failed model call | status ERROR, `exception` event, request content, no response | same |
| failed tool call | status ERROR + `exception` event; default: error text in `gen_ai.choice`; latest: no result attribute | same |
| agent identity on calls | only with `trace_attributes` (copied to every span from 1.19.0) | only with `traceAttributes` (from 1.20.0) |

### Mapping checks

`tests/test_fixtures.py` checks, on each capture, every attribute the receiver's GenAI table reads (`gateway/src/otlp/tables.rs`): operation, provider, model, tokens, finish reasons, response id (absent), agent id and name, tool name and call id, the content of the request, response, arguments and result, and the error sources. `tests/test_gateway.py` replays the fixtures through a real gateway (one token per capture) and asserts the events: seven model calls and three tool calls per capture, `body_sha256` / `args_sha256` / `result_sha256` equal to the documented hash recomputed from the fixture's own attributes and events (`tests/spans.py`), `error` on the failed calls, `body_missing` on the failed model call's response, tokens, `call_id`, `server = <service.name>:local`, the declared agent, nothing in clear, export intact with both verifiers.

| Strands span | Undenia events | Result |
| --- | --- | --- |
| `chat` | `llm.request` + `llm.response` | mapped; streamed calls identical |
| `execute_tool <tool>` | `mcp.call` + `mcp.result`, `server` = `<service.name>:local`, `call_id` = the model's tool call id | mapped (default mode: `gen_ai.tool.message` / `gen_ai.choice` events, read since #123) |
| `invoke_agent <name>`, loop cycles | none (context) | names the agent when exported in the same request |

### Gaps

1. **Receiver: tool content in latest conventions before Python 1.51.** The tool's input and output are only in `gen_ai.client.inference.operation.details` events, as `gen_ai.input.messages` / `gen_ai.output.messages`, which the table reads for model calls only: the tool call gets `args_missing` / `result_missing`. Proposed fix (receiver, out of this story's scope, see the PR's coordinator follow-ups): on tool-call spans with neither `gen_ai.tool.call.arguments` nor a `gen_ai.tool.message` event, hash `gen_ai.input.messages` / `gen_ai.output.messages` (attribute or inside the details event) as arguments and result. Fallback only, so the hashes of Strands 1.51+ and other frameworks do not change. Meanwhile the guide recommends the default conventions (or 1.51+).
2. **Strands: failed tool call in latest mode has no result.** Strands records the failure in the span status only; the `mcp.result` has `error` and `result_missing`. Framework behaviour, documented.
3. **Strands: provider is the framework (Python `strands-agents`) or the service name (TypeScript).** `provider` does not say who answered. The guide shows the optional fix, `trace_attributes={"gen_ai.provider.name": "openai"}` (custom attributes are applied after Strands' own, and the receiver prefers `gen_ai.provider.name`; tested), and the gateway's LLM proxy records the real provider anyway.
4. **Strands: no response id, no response model.** `response_id` is absent and `model` is the requested model. Framework behaviour.
5. **Strands: the agent is named on the run span only.** Python ignores `Agent(agent_id=...)` in its spans; TypeScript puts `gen_ai.agent.id` on the run span only. The run span ends last, so calls exported in an earlier batch than their run span (long runs, 5 s batches by default) fall back to `service.name` (tested live: `test_live_long_run_needs_trace_attributes`). **Fixed by the documented setup**: `trace_attributes` / `traceAttributes` with `gen_ai.agent.id` and `gen_ai.agent.name`, which Strands copies to every span of the agent. This is why no helper package is needed. A receiver that remembered a trace's agent across requests would cover setups that forget the attributes (follow-up, low priority).
6. **Strands Python before 1.36 flushes in the agent's thread** (see Releases) and **before 1.23 ignores `OTEL_SERVICE_NAME`** (every service is `strands-agents`). Both outside the supported range.
7. **TypeScript: the default exporter sends OTLP/JSON**, which the receiver accepts (tested end to end). **`provider.shutdown()` rejects** when the final flush fails: an application that awaits it unguarded exits with an error when the gateway is down. The examples catch it, and the guide says so.
8. **Usage repeated on the run span** (both names in default mode): the receiver reads usage on model-call spans only (design 0002), so nothing is double counted.

### Setup (what the guide documents)

Python:

```python
telemetry = StrandsTelemetry().setup_otlp_exporter(
    endpoint="https://gateway.example.com/v1/otlp/traces",
    headers={"Authorization": f"Bearer {token}"},
    compression=Compression.Gzip,
    timeout=5,
)
agent = Agent(..., name="invoice_agent",
              trace_attributes={"gen_ai.agent.id": "invoice-agent-1", "gen_ai.agent.name": "invoice_agent"})
```

or the standard `OTEL_EXPORTER_OTLP_TRACES_*` variables with `setup_otlp_exporter()`. TypeScript: `setupTracer({ exporters: { otlp: true } })` with the same variables and `traceAttributes`. `OTEL_SERVICE_NAME` names the application (`via`, `server = <service>:local`). Strands' batch processor (bounded queue of 2048, export from a background thread) is the default; the exporter timeout bounds every request (seconds in Python, milliseconds in JavaScript for `OTEL_EXPORTER_OTLP_TRACES_TIMEOUT`).

### Packaging

No package. `integrations/strands/` holds the examples (`examples/invoice_agent.py`, `typescript/examples/invoice-agent.ts`), the four-case apps, the fixture capture, the tests and the end-to-end check; the Python and npm projects there are private (`package = false`, `"private": true`) and only pin what the tests run with. No release workflow.

### Trust model

Unchanged from design 0002. The application declares; the gateway attributes every event to the token, keeps the agent named by the spans as `declared_agent_id` / `declared_agent_name`, writes `via = {service.name, service.version}` and never trusts `source` from a client. The application can omit or invent spans and choose any `trace_attributes`; it cannot alter what is chained. Content travels in clear (over TLS) to the gateway, which hashes it at reception and drops it; teams that refuse that set `otlp.content: reject` (Strands has no switch to stop capturing, so spans with content are then refused). For evidence signed by construction the model calls also go through the gateway's LLM proxy (the end-to-end test does both).

### Failure behaviour

Spans leave from the batch processor's thread (Python) or the batch processor's timers (TypeScript). A gateway that is slow (3 s per request), refusing the token (401), failing (500, 503) or down, and a full queue, never break or slow the agent: `tests/test_failure_isolation.py` times both apps against a healthy baseline; `e2e/run.py` runs them with a refused token and with the gateway down. An exporter that raises is isolated by the SDK (`test_a_broken_exporter_never_breaks_the_agent`).

## Security considerations

- Content reaches the gateway in clear inside TLS; nothing is stored or logged in clear. Tested: a Hypothesis property test generates prompts, system prompts, tool arguments, results and answers, runs a real Strands agent whose spans go to a real gateway, and checks that none appears in the export, raw or JSON-escaped; the end-to-end check does the same with fixed marks in both languages, the provider key and the gateway token; the fixture replay checks the placeholders, names and error messages.
- The gateway token goes in the `Authorization` header (or `OTEL_EXPORTER_OTLP_TRACES_HEADERS`), never in the URL; the guide requires `https` off loopback.
- Exception messages (which can hold content: the failed tool's message is a canary in the tests) are not copied: only the exception type and `error_message_sha256`.
- Fixtures hold only placeholder content (tested: no canary, key, path, host name or `Bearer`).

## Alternatives

- **A helper package** (a span processor copying the run's agent onto its calls, as `undenia-pydantic-ai` does): `trace_attributes` already does it in every supported release, with no dependency. Rejected; would only be needed for Python 1.0 to 1.18 and TypeScript before 1.20, which are outside the range for other reasons or very old.
- **A native connector through Strands hooks** (`HookProvider`: `BeforeModelCallEvent`, `AfterToolCallEvent`...) declaring through the Python SDK: hashes in-process, but duplicates the receiver and the spans teams already export, and needs a package per language. Rejected; may be reconsidered if content must never leave the process even in TLS.
- **Supporting Python 1.19–1.35 with a processor that ignores Strands' per-span `force_flush`**: a workaround for a fixed bug, adding code users must paste. Rejected; upgrade instead.

## Validation

- Unit and mapping tests on the eight captures; in-process tests of the apps and the examples against the fake provider (no network, no key); failure isolation in both languages; gateway replay of the fixtures with both verifiers; live runs through a real gateway (both conventions, TypeScript over OTLP/JSON, long run with and without `trace_attributes`); property test of no leak. Coverage 96 % of the example and app code. ruff, mypy strict, tsc strict, eslint (`strictTypeChecked`) clean.
- `e2e/run.py`: model calls through the gateway's LLM proxy, spans to its receiver, the Python app in both conventions, both examples, the TypeScript app, refused and unreachable gateway in both languages; export verified with `undenia-verify` and `undenia-verify-py`. Run locally with Strands 1.70.0 and 1.36.0 (Python) and 1.29.0 (TypeScript).
- CI `integrations-strands.yml`: lowest (1.36.0 / 1.20.0), locked, latest; end-to-end on all three; weekly re-capture of the latest releases compared with the committed attribute sets; an issue opened when the weekly run fails.

## Open questions

- Gap 1 receiver fix: fallback to the messages attributes on tool spans (preferred), or leave latest-mode users of Strands 1.36–1.50 with `args_missing`?
- Should the receiver remember a trace's agent across requests (gap 5 without `trace_attributes`)?
- Phase 4 (community: a link in Strands' observability docs) is for a maintainer once the page is live.
