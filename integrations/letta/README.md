# Letta → Undenia

[![Tested with Letta Code 0.32.0 to latest](https://img.shields.io/badge/tested%20with%20Letta%20Code-0.32.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#letta) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-letta.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-letta.yml?query=event%3Aschedule)

Records every model call and MCP tool call of [Letta Code](https://docs.letta.com/letta-code/) agents as tamper-evident evidence, by sending them through [`undenia-gateway`](../../gateway/README.md): `llm.request` + `llm.response` and `mcp.call` + `mcp.result`, observed, chained and signed by the gateway, with hashes instead of content.

There is **no package to install**: two commands. Guide: [docs.undenia.com, Letta](https://docs.undenia.com/latest/en/guides/letta/). Design: [0038](../../design/0038-letta.md).

| | Supported | Tested |
| --- | --- | --- |
| Letta Code (`@letta-ai/letta-code`), agents on your machine | 0.32 and later | 0.32.0, 0.34.129, latest |
| Agents in Letta Cloud | no: Letta's servers call the models | |

## Setup

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent letta-alice --name "Letta (alice)"
export UNDENIA_GATEWAY_TOKEN=<gateway token>       # never a provider key
letta backend local
letta connect openai-compatible --base-url https://gateway.example.com/openai/v1 --api-key "$UNDENIA_GATEWAY_TOKEN"
```

then, in `letta`: `/mcp add --transport http records https://gateway.example.com/mcp/records --auth-env UNDENIA_GATEWAY_TOKEN`.

What is recorded, the trust model and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `e2e/install_letta.sh` | installs a release of Letta Code from npm |
| `e2e/session.py` | sets the real Letta Code up as the guide says and runs it, headless |
| `e2e/fake_provider.py`, `e2e/fake_mcp.py` | a model provider and an MCP server on loopback (no network, no key) |
| `e2e/run.py` | end to end: tool calls, a refused call, a refused token, a gateway that is down; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | a no-leak property test with the real Letta Code |

`/mcp` exists in the interactive interface only: the tests write in Letta's settings what it writes there.

## Development

```bash
cd integrations/letta
uv sync --locked
export LETTA_BIN=$(e2e/install_letta.sh tested /tmp/letta-code | tail -n 1)
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run mypy`.

## License

Apache-2.0.
