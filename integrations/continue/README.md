# Continue → Undenia

[![Tested with Continue 1.5.40 to latest](https://img.shields.io/badge/tested%20with%20Continue-1.5.40%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#continue) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-continue.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-continue.yml?query=event%3Aschedule)

Records every model call and MCP tool call of [Continue](https://continue.dev) as tamper-evident evidence, by sending them through [`undenia-gateway`](../../gateway/README.md): `llm.request` + `llm.response` and `mcp.call` + `mcp.result`, observed, chained and signed by the gateway, with hashes instead of content.

There is **no package to install**: one configuration file. Guide: [docs.undenia.com, Continue](https://docs.undenia.com/latest/en/guides/continue/). Design: [0037](../../design/0037-continue.md).

> Continue is no longer maintained by its authors. The setup works with its last releases.

| | Supported | Tested |
| --- | --- | --- |
| Continue's command line (`@continuedev/cli`) | 1.5.40 and later | 1.5.40, 1.5.47, latest |
| VS Code and JetBrains extensions | same configuration file | not tested |

## Setup

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent continue-alice --name "Continue (alice)"
cp config/config.yaml ~/.continue/config.yaml      # then set the gateway's address
export UNDENIA_GATEWAY_TOKEN=<gateway token>       # never a provider key
```

What is recorded, the trust model and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `config/config.yaml` | the configuration file to copy |
| `e2e/install_continue.sh` | installs a release of the command line from npm |
| `e2e/session.py` | runs the real command line, headless, with the configuration file |
| `e2e/fake_provider.py`, `e2e/fake_mcp.py` | a model provider and an MCP server on loopback (no network, no key) |
| `e2e/run.py` | end to end: tool calls, a refused call, a refused token, a gateway that is down; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | the configuration file, and a no-leak property test with the real command line |

## Development

```bash
cd integrations/continue
uv sync --locked
export CONTINUE_BIN=$(e2e/install_continue.sh locked /tmp/continue-cli | tail -n 1)
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run mypy`.

## License

Apache-2.0.
