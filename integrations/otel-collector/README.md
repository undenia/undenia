# OpenTelemetry Collector setup

[![Tested with OpenTelemetry Collector Contrib 0.146.1 to latest](https://img.shields.io/badge/tested%20with%20OpenTelemetry%20Collector%20Contrib-0.146.1%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#opentelemetry-collector) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-otel-collector.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-otel-collector.yml?query=event%3Aschedule)

Send the GenAI spans of all your services to Undenia from the OpenTelemetry
Collector you already run, without touching application code. One more
configuration file adds a `traces/undenia` pipeline: it keeps only the spans
`undenia-gateway` reads (model calls, tool calls, agent spans), batches them
and sends them with the standard `otlphttp` exporter and a gateway token to
`POST /v1/otlp/traces`. The gateway chains and signs them as declared events
and reduces prompts, answers, tool arguments and results to SHA-256 on
arrival. Your own pipelines are not changed.

```bash
export UNDENIA_ENDPOINT=https://undenia-gateway.internal:8787
export UNDENIA_TOKEN="$(undenia-gateway token --config gateway.yaml --agent otel-collector-prod --ttl 2592000)"
otelcol-contrib --config your-config.yaml --config config/undenia.yaml
```

Requires `otelcol-contrib` 0.146.1 or later (or any distribution with the
`filter` and `batch` processors and the `otlphttp` exporter) and a Collector
receiver named `otlp`.

- User guide: [`docs/.../guides/otel-collector.md`](../../docs/src/content/docs/en/guides/otel-collector.md),
  also in [French](../../docs/src/content/docs/fr/guides/otel-collector.md) and
  [Spanish](../../docs/src/content/docs/es/guides/otel-collector.md).
- Design: [`design/0017-otel-collector.md`](../../design/0017-otel-collector.md).
- What the gateway records from spans: [OpenTelemetry guide](../../docs/src/content/docs/en/guides/otel.md)
  and [`design/0002-otel-receiver.md`](../../design/0002-otel-receiver.md).

## What is in this folder

| Path | Purpose |
| --- | --- |
| `config/undenia.yaml` | The Undenia pipeline, to load next to your configuration: `filter/undenia` → `batch/undenia` → `otlphttp/undenia`. |
| `config/undenia-whole-traces.yaml` | Optional overlay: forward whole traces that contain a GenAI span (tail sampling that keeps every such trace), so the agent of each call is always resolved. |
| `config/standalone.yaml` | A minimal Collector (OTLP gRPC and HTTP in, health check) for teams that do not run one yet. |
| `helm/values.yaml` | Values for the official `opentelemetry-collector` Helm chart. |
| `examples/compose/` | Docker Compose example with the official contrib image. |
| `e2e/app.py` | A service instrumented with OpenTelemetry (openai-v2 instrumentation, agent, tool, HTTP and database spans). |
| `e2e/run.py` | End-to-end check through the real Collector and `undenia-gateway`, export verified with both verifiers. |
| `e2e/harness.py`, `e2e/checks.py` | Process management and the checks shared by the tests and the end-to-end script. |
| `e2e/install_otelcol.sh`, `e2e/otelcol-versions.txt` | Installs the official Collector (image pinned by digest) for the lowest, locked or latest release. |
| `tests/` | Configuration tests, fixture tests (what the Collector forwards), and integration tests with the real Collector: validation of every combination and of the rendered Helm chart, a property test that no content reaches the chain in clear, failure isolation. |

## Run the tests

```bash
cargo build -p undenia-gateway -p undenia-verify      # from the repository root
cd integrations/otel-collector
uv sync --locked
uv run --no-sync pytest                               # unit and configuration tests
e2e/install_otelcol.sh locked /tmp/otelcol            # needs docker
OTELCOL_BIN=/tmp/otelcol/otelcol-contrib UNDENIA_BIN_DIR=$PWD/../../target/debug \
  uv run --no-sync pytest --no-cov -m collector       # with the real Collector
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug \
  --collector bin:/tmp/otelcol/otelcol-contrib        # or docker:<image>, compose:examples/compose/compose.yaml
```

Refresh the fixture of what the Collector forwards with
`e2e/run.py ... --fixtures tests/fixtures/forwarded`.
