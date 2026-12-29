# Aider → Undenia

[![Tested with Aider 0.84.0 to latest](https://img.shields.io/badge/tested%20with%20Aider-0.84.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#aider) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-aider.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-aider.yml?query=event%3Aschedule)

Records every model call of [Aider](https://aider.chat) as tamper-evident evidence, by sending its calls through [`undenia-gateway`](../../gateway/README.md): `llm.request` + `llm.response`, observed, chained and signed by the gateway, with hashes instead of prompts and code.

There is **no package to install**: one configuration file. Guide: [docs.undenia.com, Aider](https://docs.undenia.com/latest/en/guides/aider/). Design: [0036](../../design/0036-aider.md).

| | Supported | Tested |
| --- | --- | --- |
| Aider (`aider-chat`) | 0.84 and later | 0.84.0, 0.86.2, latest |

## Setup

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent aider-alice --name "Aider (alice)"
cp config/aider.conf.yml ~/.aider.conf.yml    # then set the gateway's address
export OPENAI_API_KEY=<gateway token>         # never a provider key
aider
```

What is recorded, the trust model and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `config/aider.conf.yml` | the configuration file to copy |
| `e2e/session.py` | runs the real Aider, headless, in a throw-away repository |
| `e2e/fake_provider.py` | an OpenAI-compatible provider on loopback (no network, no key) |
| `e2e/run.py` | end to end: a change, a streamed one, a refused call, a refused token, a gateway that is down; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | the configuration file, and a no-leak property test with the real Aider |

## Development

```bash
cd integrations/aider
uv sync --locked
uv tool install --python 3.12 aider-chat==0.86.2   # apart: it pins its own dependencies
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run mypy`.

## License

Apache-2.0.
