# Undenia for Microsoft Agent Framework

[![Tested with Microsoft Agent Framework 1.0.0 to latest](https://img.shields.io/badge/tested%20with%20Microsoft%20Agent%20Framework-1.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#microsoft-agent-framework) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-microsoft-agent-framework.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-microsoft-agent-framework.yml?query=event%3Aschedule)

[Microsoft Agent Framework](https://github.com/microsoft/agent-framework)
already describes every model call and tool call with OpenTelemetry GenAI
spans, in Python and .NET. Send them to `undenia-gateway`'s OTLP receiver
(`POST /v1/otlp/traces`) and each model call becomes `llm.request` +
`llm.response`, each tool call `mcp.call` + `mcp.result`: declared events,
chained and signed by the gateway, attributed to the gateway token, with
prompts, answers, tool arguments and results reduced to SHA-256 at reception.

No package is required. This folder holds:

- `undenia-agent-framework`, an optional Python helper (`src/`): one call to
  set the exporter up and turn Agent Framework's instrumentation on with the
  content the gateway hashes, and `AgentIdentityProcessor`, which names the
  agent on every model and tool span (Agent Framework only names it on the
  `invoke_agent` span, which is exported last);
- the example apps (Python and .NET), the end-to-end check through a real
  gateway, the fixtures captured from Agent Framework for Python 1.0.0 and
  1.29.0 and for .NET 1.29.0, and the tests.

User guide (setup in Python and .NET, content capture, what is recorded,
limits):
[`docs/.../guides/microsoft-agent-framework.md`](../../docs/src/content/docs/en/guides/microsoft-agent-framework.md),
also in [French](../../docs/src/content/docs/fr/guides/microsoft-agent-framework.md)
and [Spanish](../../docs/src/content/docs/es/guides/microsoft-agent-framework.md).
Design: [`design/0021-microsoft-agent-framework.md`](../../design/0021-microsoft-agent-framework.md).

## Quick start (Python)

Without the helper (Agent Framework's own setup):

```bash
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer <gateway token>"  # a plain space, not %20
export ENABLE_SENSITIVE_DATA=true
export OTEL_SERVICE_NAME=invoice-app
```

```python
from agent_framework.observability import configure_otel_providers

configure_otel_providers()
```

With the helper:

```bash
pip install undenia-agent-framework
export UNDENIA_ENDPOINT=https://gateway.example.com UNDENIA_TOKEN=<gateway token>
```

```python
import undenia_agent_framework

undenia_agent_framework.instrument(service_name="invoice-app")
```

Keep sensitive data on (off by default in Agent Framework) and the latest
GenAI conventions (the default; the helper enforces both): the gateway needs
the content to hash it, and drops the clear text at reception. .NET: see the
guide and `dotnet/Program.cs`.

## What is in this folder

| Path | Purpose |
| --- | --- |
| `src/undenia_agent_framework/` | `instrument()`, `enable_agent_framework()`, `AgentIdentityProcessor`, `CountingExporter` |
| `examples/plain_otel.py`, `examples/with_helper.py` | Minimal apps: one agent, one tool, OTLP exporter to the gateway with the token header (run by the end-to-end check) |
| `e2e/app.py` | Every case the receiver must map: tool call, streamed run, failed model call, failed tool call, Chat Completions client; four setups (`plain`, `manual`, `helper`, `capture`) |
| `e2e/fake_provider.py` | Fake OpenAI-compatible provider on loopback (Responses and Chat Completions, plain and streamed, a failing model) |
| `e2e/harness.py` | A real `undenia-gateway` on loopback: tokens, export, both verifiers |
| `e2e/run.py` | End-to-end check: model calls through the gateway's LLM proxy, spans to its OTLP receiver, with each setup; the gateway down, refusing the token, or given a `Bearer%20` header; export verified with `undenia-verify` and `undenia-verify-py`; hashes, agent identity and leaks checked |
| `dotnet/` | The same cases in .NET (`Microsoft.Agents.AI`, `UseOpenTelemetry`, OTLP exporter), run live through the gateway by `tests/test_dotnet.py` |
| `fixtures/capture.py` | Captures the OTLP requests of `e2e/app.py` (or of the .NET app) with the receiver's capture harness (`gateway/tests/otlp/capture/`: scrubber, attribute summary) |
| `tests/` | Unit tests of the helper, mapping checks on the fixtures, integration tests with a real Agent Framework and the fake provider, failure isolation, and (with the gateway binaries) fixture replay, live runs, the .NET app and a property test that no content reaches the chain |

## Run

```bash
cargo build -p undenia-gateway -p undenia-verify      # from the repository root
cd integrations/microsoft-agent-framework
uv sync --locked
uv run --no-sync pytest                                # gateway tests need the binaries
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

The .NET app (needs the .NET 10 SDK):

```bash
(cd dotnet && dotnet restore --locked-mode && dotnet build -c Release --no-restore)
UNDENIA_BIN_DIR=../../target/debug UNDENIA_DOTNET_APP=$PWD/dotnet/bin/Release/net10.0/InvoiceAgent.dll \
  uv run --no-sync pytest tests/test_dotnet.py
```

Lint and types: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## Refresh the fixtures

```bash
uv run --no-sync python fixtures/capture.py --out tests/fixtures/1.29.0
uv run --no-sync python fixtures/capture.py --out tests/fixtures/1.29.0-baseline \
  --env OTEL_SEMCONV_STABILITY_OPT_IN=http
uv run --no-sync --with agent-framework-core==1.0.0 --with agent-framework-openai==1.0.0 \
  --with 'openai<3' --with opentelemetry-sdk==1.39.0 --with opentelemetry-api==1.39.0 \
  --with opentelemetry-exporter-otlp-proto-http==1.39.0 \
  python fixtures/capture.py --out tests/fixtures/1.0.0
uv run --no-sync python fixtures/capture.py --out tests/fixtures-dotnet/1.29.0 \
  --env 'APP_VERSIONS={"Microsoft.Agents.AI": "1.29.0", "Microsoft.Extensions.AI": "11.0.1", "OpenTelemetry": "1.22.0"}' \
  -- dotnet dotnet/bin/Release/net10.0/InvoiceAgent.dll
```

Each request holds the spans of one case. Prompts, instructions, answers,
arguments and results are canaries replaced by `MARK`, stack traces are
replaced; no real provider and no real key are used.

## License

Apache-2.0.
