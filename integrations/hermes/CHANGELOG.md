# Changelog

All notable changes to `hermes-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Hermes Agent plugin (`hermes_agent.plugins` entry point `undenia`, and a directory plugin in `plugin/` for `hermes plugins install`) that declares `llm.request` / `llm.response` for every model call of the agent loop and auxiliary model calls, and `mcp.call` / `mcp.result` for every tool call (#57).
- Agent identity from the Hermes profile (`UNDENIA_HERMES_AGENT_ID`, `UNDENIA_HERMES_DEFAULT_AGENT`).
- Strict mode for tool calls (`UNDENIA_HERMES_STRICT=true`): a tool call that Undenia does not accept in time is blocked.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- The mapping as pure functions (`api_request_event`, `tool_call_event`, ...), tests on hook arguments captured from Hermes 0.16.0, 0.19.0 and 1.0.6, integration tests with a real Hermes and a fake provider, an end-to-end check through `undenia-gateway`, and a release workflow for PyPI.
