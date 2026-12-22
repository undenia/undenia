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
uv run --locked python scrub.py check ../../fixtures/otlp/strands
```

Each capture writes the scrubbed request bodies (`NN-<spans>-spans-<root
span>.pb`), `attributes.json` (attribute keys and event names per scope and
span class: what the weekly canary diffs) and `versions.json`.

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
