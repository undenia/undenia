# Changelog

All notable changes to `@undenia/openclaw` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Native OpenClaw plugin `undenia` (`openclaw.plugin.json`, `definePluginEntry`), configured in `plugins.entries.undenia.config` (#56).
- `llm_input` / `llm_output` → `llm.request` / `llm.response`, paired per model attempt; failed attempts carry `error` and `error_code`, never the message.
- `before_tool_call` / `after_tool_call` → `mcp.call` / `mcp.result`; tools of configured MCP servers (`<server>__<tool>`) keep their server name, other tools use `openclaw:local`.
- Agent identity from the OpenClaw agent id, else the session id, or a fixed `agentId`.
- Strict mode (`strict: true`): a tool call is blocked when its `mcp.call` is not accepted by the sensor or the gateway within `strictTimeoutMs`.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- Unit, property, failure-isolation and integration tests (real `openclaw agent exec` with a fake provider), end-to-end check through `undenia-gateway`, CI on the lowest, locked and latest OpenClaw releases, npm release workflow with provenance, ClawHub metadata.

### Changed

- Strict mode sends the `mcp.call` with the SDK's `Client.sendNow()` instead of encoding the envelope itself; strict deliveries are now counted in the SDK client's counters. Needs `@undenia/sdk` 0.2.0 (#108).
