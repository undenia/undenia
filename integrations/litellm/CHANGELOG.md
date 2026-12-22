# Changelog

All notable changes to `undenia-litellm` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaLogger`, a LiteLLM callback that declares `llm.request` / `llm.response` for every model call and `mcp.call` / `mcp.result` for every MCP tool call, for the SDK and the proxy (#44, #45).
- `proxy_handler_instance`, configured from `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_LITELLM_AGENT_FROM` and `UNDENIA_LITELLM_DEFAULT_AGENT`.
- Agent identity from the LiteLLM virtual key, team, user or end user.
- `build_events` and `resolve_agent`, the mapping without LiteLLM.
- Strict mode (`strict=True`, `UNDENIA_LITELLM_STRICT=true`, proxy only): each model call is declared before LiteLLM sends it, and refused with HTTP 503 when Undenia does not accept the declaration in time (#46).
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- Docker Compose example (LiteLLM proxy, connector, undenia-gateway behind TLS), tested in CI; latency benchmark; release workflow for PyPI (#48).
