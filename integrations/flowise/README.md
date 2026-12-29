# Flowise → Undenia

[![Tested with Flowise 3.1.0 to latest](https://img.shields.io/badge/tested%20with%20Flowise-3.1.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#flowise) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-flowise.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-flowise.yml?query=event%3Aschedule)

Verified setup that records the model calls and MCP tool calls of [Flowise](https://github.com/FlowiseAI/Flowise) as tamper-evident evidence, by sending them through `undenia-gateway`. Nothing to install in Flowise.

Guide: [docs.undenia.com, Flowise](https://docs.undenia.com/latest/en/guides/flowise/). Design: [0043](../../design/0043-flowise.md).

| | Supported | Tested |
| --- | --- | --- |
| Flowise | 3.1.0 and later | 3.1.0, 3.1.4, latest |

## Contents

| Path | What |
| --- | --- |
| `config/flowise.env` | environment to add to Flowise |
| `config/mcp.json` | configuration of the Custom MCP node |
| `e2e/run.py` | end to end with the official image and PostgreSQL: chatflow, agentflow, MCP tools, OpenAI and Anthropic models, failures, a refused token, a stopped gateway; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | the shipped files, and a no-leak property test |

## Development

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
cd integrations/flowise
uv sync --locked && uv run --no-sync pytest        # needs Docker, about 10 GB
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --version tested
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## License

Apache-2.0. Flowise has its own license; none of its code is here.
