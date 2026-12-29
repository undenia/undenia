# browser-use → Undenia

[![Tested with browser-use 1.0.0 to latest](https://img.shields.io/badge/tested%20with%20browser--use-1.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#browser-use) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-browser-use.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-browser-use.yml?query=event%3Aschedule)

Records every model call and tool call of [browser-use](https://github.com/browser-use/browser-use) agents, each cell of Python they run in the browser included, as tamper-evident evidence. browser-use runs on Pydantic AI, whose OpenTelemetry spans go to the [OTLP receiver](../otel/README.md) of `undenia-gateway`: `llm.request` + `llm.response` and `mcp.call` + `mcp.result`, with hashes instead of content.

There is **no package to install**: a few lines of configuration. Guide: [docs.undenia.com, browser-use](https://docs.undenia.com/latest/en/guides/browser-use/). Design: [0039](../../design/0039-browser-use.md).

| | Supported | Tested |
| --- | --- | --- |
| browser-use | 1.0 and later, below 2 | 1.0.0, 1.0.12, latest |

browser-use 0.x has another architecture and is not covered.

## Setup

Copy `setup_tracing()` from [`examples/check_invoice.py`](examples/check_invoice.py), call it once, and set `OTEL_SERVICE_NAME` and the `OTEL_EXPORTER_OTLP_TRACES_*` variables of the guide.

## Contents

| Path | What |
| --- | --- |
| `examples/check_invoice.py` | the smallest recorded browser agent |
| `e2e/app.py` | three runs in a real browser: a page read and judged, a failed tool, a refused model call |
| `e2e/fake_provider.py` | the model and the web page, on loopback (no network, no key) |
| `e2e/run.py` | end to end: model calls through the gateway's LLM proxy, spans to its receiver, a refused token, a receiver that is down; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | a no-leak property test in a real browser |

## Development

```bash
cd integrations/browser-use
uv sync --locked && uv pip install browser-use==1.0.12   # apart: it pins pillow
export CHROME_PATH=/usr/bin/google-chrome
cargo build -p undenia-gateway -p undenia-verify          # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## License

Apache-2.0.
