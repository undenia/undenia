# AutoGPT → Undenia

[![Tested with AutoGPT 0.12.2 to latest](https://img.shields.io/badge/tested%20with%20AutoGPT-0.12.2%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#autogpt) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-autogpt.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-autogpt.yml?query=event%3Aschedule)

Verified setup that records the model calls and MCP tool calls of [AutoGPT](https://github.com/Significant-Gravitas/AutoGPT) as tamper-evident evidence, by sending them through `undenia-gateway`. Nothing to install in AutoGPT.

Guide: [docs.undenia.com, AutoGPT](https://docs.undenia.com/latest/en/guides/autogpt/). Design: [0044](../../design/0044-autogpt.md).

| | Supported | Tested |
| --- | --- | --- |
| AutoGPT | 0.12.2 and later | 0.12.2, 0.12.27, latest |

## Contents

| Path | What |
| --- | --- |
| `config/autogpt.env` | environment to add to AutoGPT |
| `e2e/run.py` | end to end with the official all-in-one image: AI blocks, MCP Tool block, chat, failures, a refused token, a stopped gateway; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | the shipped file, and a no-leak property test |

## Development

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
cd integrations/autogpt
uv sync --locked && uv run --no-sync pytest        # needs Docker, about 6 GB
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --version tested
```

Older images, such as 0.12.22, download two files of tiktoken when they start. Where that is refused, set `AUTOGPT_TIKTOKEN_DIR` to a copy of `/opt/tiktoken` from a later image.

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## License

Apache-2.0. AutoGPT has its own license; none of its code is here.
