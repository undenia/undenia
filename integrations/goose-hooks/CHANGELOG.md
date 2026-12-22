# Changelog

All notable changes to `undenia-goose-hooks` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- A Goose plugin (Open Plugins layout, `~/.agents/plugins/undenia`) whose `PostToolUse` / `PostToolUseFailure` hooks declare `mcp.call` / `mcp.result` with server `goose:local` for Goose's built-in tools, hashes only (#115).
- `--mode pre-and-post`: the call is also declared from `PreToolUse`, before the tool runs.
- `undenia-goose-hooks install | check | uninstall`; extensions already routed through `undenia-gateway` are detected in Goose's `config.yaml` and skipped.
- Failure isolation: the hook always exits 0 and prints nothing, is bounded by `--timeout`, logs losses without content and declares their count (`connector_dropped`) later.
- Support for Goose 1.34.0 and newer (call ids from 1.48, results from 1.64).
