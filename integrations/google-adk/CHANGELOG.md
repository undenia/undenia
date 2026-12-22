# Changelog

All notable changes to `google-adk-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaPlugin`, a Google ADK plugin (`BasePlugin`) that declares `llm.request` / `llm.response` for every model call and `mcp.call` / `mcp.result` for every tool call of every agent of an app, including failed and cancelled calls (#66).
- Model callbacks paired per invocation, branch and agent, tool callbacks by function call id; streamed chunks counted, the final response declared once.
- Agent identity `<app>/<agent>` (`agent_id_format`, `agent_id`); session and user ids recorded as SHA-256 only.
- MCP tools named after their server host or stdio command file name; other tools on `google-adk:local` with their ADK class in `tool_type`.
- Strict mode for tool calls and model calls (`strict`, `strict_timeout`): a call that Undenia does not accept is not run.
- Configuration from `UNDENIA_*` environment variables, so `adk web --extra_plugins google_adk_undenia.UndeniaPlugin` works without code.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- Fixtures recorded from ADK 1.9.0, 1.40.0 and 2.17.1, quickstart example tested in CI, end-to-end script through `undenia-gateway`, release workflow for PyPI.
