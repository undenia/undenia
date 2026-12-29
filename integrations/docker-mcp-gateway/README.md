# Docker MCP Gateway → Undenia

[![Tested with Docker MCP Gateway 0.40.4 to latest](https://img.shields.io/badge/tested%20with%20Docker%20MCP%20Gateway-0.40.4%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#docker-mcp-gateway) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-docker-mcp-gateway.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-docker-mcp-gateway.yml?query=event%3Aschedule)

Verified setup that records every tool call made through [Docker MCP Gateway](https://github.com/docker/mcp-gateway) as tamper-evident evidence: `undenia-gateway` goes in front of it, over HTTP or stdio. Nothing to install in Docker.

Guide: [docs.undenia.com, Docker MCP Gateway](https://docs.undenia.com/latest/en/guides/docker-mcp-gateway/). Design: [0042](../../design/0042-docker-mcp-gateway.md).

| | Supported | Tested |
| --- | --- | --- |
| Docker MCP Gateway | 0.40.4 and later | 0.40.4, 0.44.3, latest |

## Contents

| Path | What |
| --- | --- |
| `config/gateway.yaml` | HTTP: the block to add to the configuration of `undenia-gateway` |
| `config/mcp.json` | stdio: the MCP client configuration |
| `e2e/run.py` | end to end with the official image and a server in a container: HTTP, stdio, calls at the same time, failures, refused tokens, a stopped gateway; export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | the shipped files, and a no-leak property test |

## Development

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
cd integrations/docker-mcp-gateway
uv sync --locked && uv run --no-sync pytest        # needs Docker
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --version tested
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.
