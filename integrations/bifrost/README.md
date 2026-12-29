# Bifrost → Undenia

[![Tested with Bifrost 2.0.0 to latest](https://img.shields.io/badge/tested%20with%20Bifrost-2.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#bifrost) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-bifrost.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-bifrost.yml?query=event%3Aschedule)

Records every model call and MCP tool call that goes through [Bifrost](https://github.com/maximhq/bifrost) as tamper-evident evidence, under the virtual key that made it. Bifrost's OpenTelemetry plugin sends its spans to the [OTLP receiver](../otel/README.md) of `undenia-gateway`: `llm.request` + `llm.response` and `mcp.call` + `mcp.result`, with hashes instead of content.

There is **nothing to install**: one block of configuration. Guide: [docs.undenia.com, Bifrost](https://docs.undenia.com/latest/en/guides/bifrost/). Design: [0040](../../design/0040-bifrost.md).

| | Supported | Tested |
| --- | --- | --- |
| Bifrost | 2.0 and later | 2.0.0, 2.10.0, latest |

Needs an `undenia-gateway` later than 0.1.1.

## Contents

| Path | What |
| --- | --- |
| `config/otel-plugin.json` | the block to add to `plugins` in Bifrost's `config.json` |
| `examples/config.json` | a complete Bifrost configuration: OpenAI, one MCP server, one virtual key |
| `e2e/bifrost-versions.txt` | the images tested, pinned by digest |
| `e2e/run.py` | end to end with the official image: model calls (plain, streamed, failed, refused), tool calls, a refused token, a receiver that is down; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | configuration tests and a no-leak property test through the real Bifrost |

## Development

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
cd integrations/bifrost
uv sync --locked
BIFROST_VERSION=tested UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --bifrost tested
```

Needs Docker. Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## License

Apache-2.0.
