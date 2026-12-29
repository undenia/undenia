# Framework fixture capture (OTLP receiver, phase 2b)

Captures the OTLP trace requests that real agent frameworks send, strips
their content and stores them as fixtures of the gateway's OTLP receiver
(`gateway/tests/fixtures/otlp/<framework>/`, replayed by
`gateway/tests/otlp_frameworks.rs`). Design: `design/0002-otel-receiver.md`,
section "Phase 2b".

| Fixture | Framework | Instrumentation |
| --- | --- | --- |
| `langgraph` | LangGraph | OpenInference LangChain instrumentor |
| `crewai` | CrewAI | OpenInference CrewAI + OpenAI instrumentors |
| `openai-agents` | OpenAI Agents SDK | OpenInference trace processor (the SDK's OTel bridge) |
| `strands` | Strands Agents | native, default conventions |
| `strands-latest` | Strands Agents | native, `gen_ai_latest_experimental` |
| `agent-framework` | Microsoft Agent Framework | native (`configure_otel_providers`) |
| `python-openai-v2-logs` | OpenTelemetry Python, OpenAI instrumentation | default conventions: content as **log events** (traces here, logs in `gateway/tests/fixtures/otlp-logs/`) |

### OpenLLMetry (group `openllmetry`, #77)

Replayed by `gateway/tests/otlp_openllmetry.rs` and checked by
`integrations/openllmetry/tests/` (design 0029). Each app runs four cases
inside `@agent(name="invoice_agent")`: a model call asking for the tool, the
tool call and the answer; the same streamed; a failed model call (the fake
provider answers 400 for the model `gpt-e2e-fail`); a failed tool call. Set up
with `Traceloop.init(exporter=OTLPSpanExporter())` (`apps/_traceloop.py`).

| Fixture | Instrumentation | Notes |
| --- | --- | --- |
| `openllmetry-openai` | OpenAI client, `@tool` | Traceloop SDK 0.64.2 |
| `openllmetry-openai-0.56` | the same | 0.56.1, oldest supported release (not re-captured weekly) |
| `openllmetry-openai-legacy` | the same | 0.53.4: flattened `gen_ai.prompt.N.*` attributes (not re-captured weekly) |
| `openllmetry-anthropic` | Anthropic client (`/v1/messages` of the fake provider), `@tool` | `ANTHROPIC_OPEN_TELEMETRY=false` (the SDK's own spans off) |
| `openllmetry-langchain` | LangChain / LangGraph ReAct agent | |
| `openllmetry-mcp` | MCP client over stdio (`apps/mcp_invoice_server.py`, mcp 1.30) and OpenAI | |
| `openllmetry-mcp2` | the same with mcp 2.4 | OpenLLMetry's MCP instrumentation does not start on mcp 2 |

Each app (`apps/`) runs one agent with one `lookup_invoice` tool against
`fake_provider.py` (loopback, no real provider, no real key): two model calls
and one tool call. Pins are in `frameworks.py`; frameworks are installed in a
throw-away environment per capture (`uv run --with`), never in this
project's lock file.

## Run

```bash
cd gateway/tests/otlp/capture
uv sync --locked
uv run --locked python capture.py strands          # one framework, pinned versions
uv run --locked python capture.py --all            # refresh every fixture
uv run --locked python capture.py --all --latest --out-root /tmp/latest --compare
uv run --locked python capture.py --group openllmetry    # the OpenLLMetry captures
uv run --locked python scrub.py check ../../fixtures/otlp/strands
```

Each capture writes the scrubbed request bodies (`NN-<spans>-spans-<root
span>.pb`), `attributes.json` (attribute keys and event names per scope and
span class: what the weekly canary diffs) and `versions.json`.

## OTLP/gRPC and logs, end to end

`grpc_logs_e2e.py` starts the real `undenia-gateway` with `otlp.grpc_listen`
and runs `apps/openai_v2_logs_app.py` with the official OpenTelemetry Python
exporters, once over gRPC and once over HTTP: both runs must give the same
evidence, with the log events' content hashed into the model and tool calls
(recomputed from the documented form), nothing leaked, and the app neither
broken nor held when the listener refuses its token or is down.

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv run --locked python grpc_logs_e2e.py --bin-dir ../../../../target/debug
```

## Content

Every prompt, instruction, tool result and model answer is a canary
(`CANARY-<WORD>-<digits>`). `scrub.py` replaces canaries with `MARK` wherever
they appear (keeping the shape of the content, so the receiver still hashes
it), replaces the fake key, local paths and the host name, and keeps only
`service.*` and `telemetry.*` resource attributes; then it re-checks every
request and refuses to write a fixture that still holds any of them.

## Adding a framework

1. Write `apps/<name>_app.py`: one agent, one tool returning a canary,
   prompts and instructions as canaries, model on `OPENAI_BASE_URL`, OTLP
   exporter from the standard `OTEL_EXPORTER_OTLP_*` variables.
2. Add a `Framework` to `frameworks.py` with exact pins.
3. `uv run --locked python capture.py <name>`, add it to `FRAMEWORKS` in
   `gateway/tests/otlp_frameworks.rs`, and record any gap in design 0002.
