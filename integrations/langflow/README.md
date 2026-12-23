# Langflow → Undenia

[![Tested with Langflow 1.13.3 to latest](https://img.shields.io/badge/tested%20with%20Langflow-1.13.3%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#langflow) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-langflow.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-langflow.yml?query=event%3Aschedule)

Records what [Langflow](https://www.langflow.org) flows do (every model call, every MCP tool call, every built-in tool call) as tamper-evident evidence, by pointing three things Langflow already has at `undenia-gateway`:

| Langflow | Points at | Recorded as |
| --- | --- | --- |
| OpenAI provider (Agent, Language Model...) | the gateway's LLM proxy | `llm.request` / `llm.response`, **observed** and signed by the gateway |
| MCP servers (MCP Tools, agents' MCP tools) | the gateway's MCP proxy | `mcp.call` / `mcp.result`, **observed**, with the gateway's tool policy |
| Arize Phoenix tracer (built in) | the gateway's [OTLP receiver](../otel/README.md) | `llm.*` and `mcp.*` (built-in tools on `<service>:local`), **declared**, content hashed at reception |

There is **no package to install**: a few environment variables and one MCP server setting. Guide: [docs.undenia.com, Langflow](https://docs.undenia.com/latest/en/guides/langflow/). Design: [0026](../../design/0026-langflow.md).

| | Supported | Tested |
| --- | --- | --- |
| Langflow (`langflow`) | 1.13.3 and later, below 2 | 1.13.3, 1.14.1, latest |

## Setup

1. Issue a gateway token for the Langflow deployment: `undenia-gateway token --agent langflow-accounting --ttl 86400 ...`.
2. Start Langflow with [`examples/langflow.env`](examples/langflow.env) (gateway URL and token filled in): `langflow run --env-file langflow.env`, `env_file:` in Docker Compose, or a Kubernetes Secret.

   ```sh
   OPENAI_API_KEY=<gateway token>
   OPENAI_BASE_URL=https://gateway.example.com/openai/v1
   LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS=gateway.example.com
   PHOENIX_COLLECTOR_ENDPOINT=https://gateway.example.com/v1/otlp/traces#
   PHOENIX_API_KEY=<gateway token>
   ARIZE_PHOENIX_BATCH=true
   OTEL_SERVICE_NAME=langflow-accounting
   ```

   The trailing `#` matters: the tracer appends `/v1/traces`, which becomes a fragment that is never sent. `ARIZE_PHOENIX_BATCH=true` is required: without it every span is exported in the flow's path, and a slow gateway slows every run.
3. Register each MCP server with the gateway's URL, in Settings → MCP Servers (URL `https://gateway.example.com/mcp/<name>`, header `Authorization: Bearer <gateway token>`), or with [`examples/configure.py`](examples/configure.py):

   ```sh
   LANGFLOW_API_KEY=... UNDENIA_TOKEN=... python configure.py --langflow http://127.0.0.1:7860 \
       --gateway https://gateway.example.com --mcp github
   ```

What leaves Langflow: model and MCP traffic goes to the gateway instead of the provider and the MCP servers (the gateway holds their keys); the tracer's spans, content included, go over TLS to the gateway, which keeps only SHA-256 hashes. Every event is attributed to the gateway token. The trust model, what is recorded and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `examples/langflow.env` | the environment of the Langflow server |
| `examples/configure.py` | registers MCP servers (and optionally the OpenAI provider) through Langflow's API; standard library only |
| `e2e/flows.py`, `e2e/cases.py` | the flows (Language Model; Agent with MCP tools and the calculator) and the five cases: model call, streamed call, failed model call, tool calls, failed tool call |
| `e2e/langflow_server.py` | a real Langflow, headless (`langflow run --backend-only`), driven through its public API |
| `e2e/fake_provider.py`, `e2e/fake_mcp.py` | an OpenAI-compatible provider and a Streamable HTTP MCP server on loopback (no network, no key) |
| `e2e/run.py` | end to end over TLS: the documented environment, the gateway's proxies and receiver, the receiver down, export verified with `undenia-verify` and `undenia-verify-py` |
| `fixtures/capture.py` | captures the tracer's real OTLP requests into `tests/fixtures/` (scrubbed: placeholder content only) |
| `tests/` | fixture checks, gateway replay, live Langflow through the gateway with a no-leak property test, failure isolation, `configure.py` |

## Development

Langflow is not in `uv.lock` (about 460 distributions, some under licenses outside the repository's allow list): install it next to the locked environment.

```bash
cd integrations/langflow
uv sync --locked --inexact
uv pip install "langflow==1.14.1"
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest --cov --cov-fail-under=90
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
uv run --no-sync python fixtures/capture.py      # refresh tests/fixtures/langflow-<installed>
```

Without Langflow or the gateway binaries, the tests that need them are skipped. Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## License

Apache-2.0.
