# agentgateway setup

[![Tested with agentgateway 1.4.1 to latest](https://img.shields.io/badge/tested%20with%20agentgateway-1.4.1%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#agentgateway) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-agentgateway.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-agentgateway.yml?query=event%3Aschedule)

Record the model and MCP tool calls that go through
[agentgateway](https://agentgateway.dev) (Linux Foundation) in Undenia, without
changing your agents. Two setups, each a few lines of agentgateway
configuration:

- **OpenTelemetry** (default): agentgateway sends its request spans to
  `undenia-gateway`'s OpenTelemetry receiver (`POST /v1/otlp/traces`). Model
  calls become `llm.request` + `llm.response`, MCP tool calls `mcp.call` +
  `mcp.result`, as declared events chained and signed by the gateway and named
  after the agent agentgateway authenticated. Nothing changes in the request
  path: if Undenia is down, agentgateway keeps serving.
- **Chain**: agentgateway forwards model and MCP traffic to `undenia-gateway`,
  which records every call it sees (observed, signed with its key, bodies
  hashed and stored encrypted), applies its MCP policy and approvals, and holds
  the provider and MCP server credentials. Policy there, evidence here; if
  Undenia is down, calls are refused (fail closed).

```bash
export UNDENIA_OTLP_HOST=undenia-gateway.internal:8787
export UNDENIA_TOKEN="$(undenia-gateway token --config gateway.yaml --agent agentgateway-prod --ttl 86400)"
# merge config/undenia-tracing.yaml (frontendPolicies.tracing) into your configuration, then
agentgateway -f config.yaml
```

Requires agentgateway 1.4.1 or later. A2A calls are not recorded yet (see the
design).

- User guide: [`docs/.../guides/agentgateway.md`](../../docs/src/content/docs/en/guides/agentgateway.md),
  also in [French](../../docs/src/content/docs/fr/guides/agentgateway.md) and
  [Spanish](../../docs/src/content/docs/es/guides/agentgateway.md).
- Design: [`design/0028-agentgateway.md`](../../design/0028-agentgateway.md).

## What is in this folder

| Path | Purpose |
| --- | --- |
| `config/undenia-tracing.yaml` | The `frontendPolicies.tracing` block to merge into your configuration: spans of model calls and MCP tool calls to the receiver, the authenticated agent as `gen_ai.agent.id`, the token in the `Authorization` header. |
| `config/undenia-tracing-content.yaml` | The same, plus the content attributes the receiver hashes (prompts, answers, tool arguments and results), which travel in clear to `undenia-gateway`. |
| `examples/otel/config.yaml` | A complete agentgateway configuration (MCP server, A2A agent, OpenAI, API key authentication naming the agent) with the tracing block. |
| `examples/chain/config.yaml` | agentgateway in front of `undenia-gateway` for MCP and model calls, one gateway token per route. |
| `examples/compose/` | The chain example with the official agentgateway image (Docker Compose). |
| `e2e/fakes.py` | Fake OpenAI-compatible provider, MCP server (Streamable HTTP), A2A agent and OTLP backend: no network, no key. |
| `e2e/harness.py`, `e2e/scenario.py` | Processes (agentgateway binary, image or Compose, `undenia-gateway`), the two setups and the traffic sent through them. |
| `e2e/checks.py` | The checks shared by the tests and the end-to-end script. |
| `e2e/run.py` | End-to-end check through the real agentgateway and `undenia-gateway`, export verified with both verifiers; `--capture` refreshes the fixtures. |
| `e2e/install_agentgateway.sh`, `e2e/agentgateway-versions.txt` | Installs the official release (checksum verified) for the lowest, locked or latest version. |
| `tests/` | Configuration tests, tests on the spans captured from agentgateway 1.4.1 and 1.8.1, and integration tests with the real binary: validation, both setups end to end, a property test that no content reaches the chain in clear, failure isolation. |

## Run the tests

```bash
cargo build -p undenia-gateway -p undenia-verify      # from the repository root
cd integrations/agentgateway
uv sync --locked
uv run --no-sync pytest                               # unit, configuration and fixture tests
e2e/install_agentgateway.sh locked /tmp/agw
AGW_BIN=/tmp/agw/agentgateway UNDENIA_BIN_DIR=$PWD/../../target/debug \
  uv run --no-sync pytest --no-cov -m agentgateway    # with the real agentgateway
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug \
  --agentgateway bin:/tmp/agw/agentgateway            # or docker:<image>, compose:examples/compose/compose.yaml
```

Refresh the captured spans with
`e2e/run.py ... --capture tests/fixtures/spans`.
