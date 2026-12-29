# Changelog

All notable changes to `contextforge-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaPlugin`, a ContextForge plugin that declares `mcp.call` / `mcp.result` for every tool invocation that goes through the gateway: federated MCP servers, REST, gRPC and A2A tools (#76).
- Tools named as their own server knows them (`server: mcp:<host>`, `tool`), with ContextForge's name in `gateway_tool`; user and correlation id recorded as SHA-256 only.
- Strict mode (`strict`, `strict_timeout`): a call that Undenia does not accept is refused with the violation code `UNDENIA_NOT_RECORDED` and never reaches the tool.
- `connector_dropped`: the number of events that could not be sent, chained in the following events.
- Fixtures recorded from ContextForge 1.0.7 and 1.1.4, integration tests with a real gateway, end-to-end script through `undenia-gateway`, release workflow for PyPI.
