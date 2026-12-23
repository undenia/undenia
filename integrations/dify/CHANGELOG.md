# Changelog

All notable changes to the Dify setup (`integrations/dify`) are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Nothing here is published as a package: the setup is configuration, and this log follows the repository.

## [Unreleased]

### Added

- `configure_dify.py`: configures a Dify workspace through its console API (standard library only): `model` installs the OpenAI-API-compatible model provider plugin from the Marketplace (pinned version) and adds a model whose API base URL is the gateway's OpenAI route and whose API key is the gateway token; `mcp` adds an MCP server through the gateway's `/mcp/<name>` proxy with the token header; `trace` turns on Dify's OpenTelemetry trace provider (Dify 1.20 or newer) for an app, to the gateway's OTLP receiver; `check` lists model providers and MCP servers that bypass the gateway; re-running a command updates its entry (token rotation) (#72).
- Docker Compose example: `docker-compose.undenia.yaml` adds `undenia-gateway` to Dify's own deployment and allows it in Dify's SSRF proxy; `gateway.yaml`, `setup.sh`, `token.sh`.
- CI run of the example against a real Dify (1.10.0, 1.21.0 and the latest release): an agent app's streamed model calls, MCP tool calls (one failing), a failed model call and its traces recorded through the gateway; failure isolation with the gateway stopped; export verified.
- Local end-to-end check with Dify's own OpenAI-API-compatible plugin and OpenTelemetry trace provider code against the gateway, export verified with both verifiers; captured fixtures.
- Documentation page in English, French and Spanish.
