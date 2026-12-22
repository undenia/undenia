# OpenTelemetry GenAI receiver: tests and tooling

[![Tested with OpenTelemetry OpenAI instrumentation 2.2b0 to latest](https://img.shields.io/badge/tested%20with%20OpenTelemetry%20OpenAI%20instrumentation-2.2b0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#opentelemetry-genai) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-otel.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-otel.yml?query=event%3Aschedule)

The receiver itself is part of `undenia-gateway` (`gateway/src/otlp/`, route
`POST /v1/otlp/traces`). Point an OTLP/HTTP trace exporter at the gateway and
every span that describes a model call or a tool call becomes Undenia
evidence, chained and signed by the gateway, with prompts, answers, tool
arguments and results reduced to SHA-256 at reception.

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_TRACES_SAMPLER=parentbased_always_on
```

- User guide (configuration, what is recorded, compatibility table, limits):
  [`docs/.../guides/otel.md`](../../docs/src/content/docs/en/guides/otel.md),
  also in [French](../../docs/src/content/docs/fr/guides/otel.md) and
  [Spanish](../../docs/src/content/docs/es/guides/otel.md).
- Design and mapping rules: [`design/0002-otel-receiver.md`](../../design/0002-otel-receiver.md).
- Gateway configuration (`otlp:` section): [`gateway/README.md`](../../gateway/README.md).

## What is in this folder

| Path | Purpose |
| --- | --- |
| `e2e/app.py` | A small agent instrumented with the OpenTelemetry SDK and `opentelemetry-instrumentation-openai-v2`: model calls (plain, streamed, failed, embeddings), an `invoke_agent` span and two `execute_tool` spans (one failed). |
| `e2e/fake_provider.py` | Fake OpenAI-compatible provider on loopback. |
| `e2e/run.py` | End-to-end check: the app's model calls go through the gateway's LLM proxy and its spans to the OTLP receiver; the export is verified with `undenia-verify` and `undenia-verify-py`, hashes are checked against the documented form, nothing leaks, and the app is not broken or held when the receiver is down or refuses its token. |
| `fixtures/capture.py` | Captures the OTLP requests of an instrumented app into `gateway/tests/fixtures/otlp/` (replayed by `gateway/tests/otlp.rs`). |
| `fixtures/apps/` | Apps used for the fixtures of other instrumentations (Pydantic AI, OpenInference, Vercel AI SDK). |

## Run

```bash
cargo build -p undenia-gateway -p undenia-verify      # from the repository root
cd integrations/otel
uv sync --locked
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

Rust tests of the receiver: `cargo test -p undenia-gateway otlp` (unit and
property tests) and `cargo test -p undenia-gateway --test otlp` (fixtures
through the real gateway).

## Refresh the fixtures

```bash
F=../../gateway/tests/fixtures/otlp
uv run --no-sync python fixtures/capture.py --out $F/python-openai-v2-latest \
  --env OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental \
  --env OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=span_only -- python e2e/app.py
uv run --no-sync python fixtures/capture.py --out $F/python-openai-v2-default \
  --env OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true -- python e2e/app.py
uv run --no-sync --with 'pydantic-ai-slim[openai]==1.107.12' python fixtures/capture.py \
  --out $F/pydantic-ai -- python fixtures/apps/pydantic_ai_app.py
uv run --no-sync --with 'openinference-instrumentation-openai==0.1.81' python fixtures/capture.py \
  --out $F/openinference-openai -- python fixtures/apps/openinference_openai_app.py
# Vercel AI SDK: see the header of fixtures/apps/vercel_ai_app.mjs, then
uv run --no-sync python fixtures/capture.py --out $F/vercel-ai-legacy -- node <scratch>/vercel_ai_app.mjs legacy
uv run --no-sync python fixtures/capture.py --out $F/vercel-ai-genai -- node <scratch>/vercel_ai_app.mjs genai
```

Each app exports one span per request (`SimpleSpanProcessor`). Prompts and
answers are placeholder marks; no real provider and no real key are used.
