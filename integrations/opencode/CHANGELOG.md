# Changelog

All notable changes to `opencode-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- OpenCode plugin (`opencode-undenia`): `tool.execute.before` → `mcp.call`, `tool.execute.after` → `mcp.result`, for built-in tools (`server` = `opencode:local`), custom tools and MCP tools (`server` = the MCP server name) (#58).
- Failed tools (no `tool.execute.after`) are declared from OpenCode's tool part events with `error: "tool_error"`; tool calls that bypass the plugin hooks are declared from the same events, marked `declared_from: "event"`.
- Permission prompts as `approval.requested` / `approval.decided`.
- Agent identity: `opencode/<agent>` claimed agent id, `session_id`, `opencode_agent`, `parent_session_id` for subagents.
- Strict mode (`strict`, `UNDENIA_OPENCODE_STRICT`): the tool call is blocked when its `mcp.call` is not accepted by Undenia within `strictTimeout` seconds.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- `opencode-undenia/core`: the connector and the pure mapping, for tests and embedding.
- Fixtures captured from OpenCode 1.19.6, integration tests against the real `opencode` binary (1.15.0, 1.19.6, latest), end-to-end script through `undenia-gateway`, release workflow for npm with provenance.

### Changed

- Strict mode sends the `mcp.call` with the SDK's `Client.sendNow()` (bounded by `strictTimeout`, aborted when late) instead of encoding the envelope itself. The `strictTransport` option is removed: strict mode uses the same transport as the queue. Needs `@undenia/sdk` 0.2.0 (#108).
