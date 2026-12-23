# Changelog

All notable changes to `@undenia/cline-hooks` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Cline `PreToolUse` / `PostToolUse` hook files that declare every tool call as `mcp.call` / `mcp.result` with `server: cline:local`, hashes only (#71). Both payload shapes: the SDK runtime (Cline CLI 3.x) and the legacy core (Cline for VS Code, Cline CLI 2.x).
- `undenia-cline-hooks install | check | uninstall`: hook files for Linux, macOS (POSIX `sh`) and Windows (PowerShell), configuration without the token (environment or token file), MCP servers already routed through `undenia-gateway` skipped, checks for hooks installed twice and for MCP servers or a provider that bypass the gateway.
- Modes `post` (default) and `pre-and-post`; strict mode, which stops the task when a call cannot be recorded.
- Bounded sending, failures logged without content and counted (`connector_dropped`).
- Fixtures captured from Cline CLI 2.18.0, 3.0.3 and 3.0.77; integration tests and an end-to-end check through `undenia-gateway` with the real Cline CLI; release workflow for npm with provenance.
