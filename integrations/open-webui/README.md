# Open WebUI → Undenia

[![Tested with Open WebUI 0.11.4 to latest](https://img.shields.io/badge/tested%20with%20Open%20WebUI-0.11.4%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#open-webui) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-open-webui.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-open-webui.yml?query=event%3Aschedule)

A filter function that records every exchange with a model and every tool call of [Open WebUI](https://github.com/open-webui/open-webui) as tamper-evident evidence: `llm.request` + `llm.response` and `mcp.call` + `mcp.result`, with hashes instead of content. It never changes a message, and a failure of Undenia never reaches the chat.

Guide: [docs.undenia.com, Open WebUI](https://docs.undenia.com/latest/en/guides/open-webui/). Design: [0041](../../design/0041-open-webui.md).

| | Supported | Tested |
| --- | --- | --- |
| Open WebUI | 0.11.4 and later | 0.11.4, 0.14.3, latest |

## Install

In Open WebUI, as an administrator: **Admin Panel → Functions → New Function**, paste [`undenia_filter.py`](undenia_filter.py), save, turn it on, and make it global. Then fill its settings (`endpoint`, `token`), or set `UNDENIA_ENDPOINT` and `UNDENIA_TOKEN` in Open WebUI's environment.

## Contents

| Path | What |
| --- | --- |
| `undenia_filter.py` | the filter, a single file |
| `e2e/install_open_webui.sh`, `e2e/open-webui-versions.txt` | install the release under test from PyPI, without torch |
| `e2e/run.py` | end to end in a real Open WebUI: API calls, chats, workspace and MCP tools, failures, a refused token, an unreachable gateway; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | the filter alone, and a no-leak property test |

## Development

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
cd integrations/open-webui
uv sync --locked && uv run --no-sync pytest
export OPEN_WEBUI_BIN=$(e2e/install_open_webui.sh tested /tmp/open-webui)
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## License

Apache-2.0. Open WebUI has its own license; none of its code is here.
