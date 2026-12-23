# Changelog

All notable changes to the Codex CLI setup (`integrations/codex`) are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Nothing here is published as a package: the setup is configuration, and this log follows the repository.

## [Unreleased]

### Added

- `setup_codex.py`: declares the `undenia` model provider (the gateway's OpenAI-compatible upstream, Responses API, key from `UNDENIA_TOKEN`) and makes it the default, wraps stdio MCP servers and points Streamable HTTP servers at the gateway's `/mcp/<name>` proxy with the entries of `undenia-gateway mcp-config --client codex`, hides `UNDENIA_*` from the commands Codex runs, turns off the built-in metrics export, and with `--otel` sends Codex's OpenTelemetry traces to the gateway's receiver through a token-file headers helper; `check` lists what bypasses the gateway, `restore` puts back the previous `config.toml` (#69).
- Example `config.toml` and administrator `requirements.toml` (provider and MCP servers enforced).
- End-to-end check with the real Codex CLI, headless (`codex exec`), through `undenia-gateway`: built-in shell commands, stdio and Streamable HTTP MCP servers, a denied tool call, a rejected model call, telemetry down, `requirements.toml`, gateway down; export verified with both verifiers; what Codex's traces and log events hold. CI on Codex 0.170.0, 0.179.0 and the latest release, weekly canary.
- Documentation page in English, French and Spanish.
- `--otel` also sends Codex's OpenTelemetry log events to the gateway's receiver (`/v1/otlp/logs`); with the receiver's Codex mapping, every tool call Codex makes, built-in tools included, is recorded as a declared `mcp.call` / `mcp.result` pair with the hashes of its arguments and output preview (#140). `check --otel` requires both exports at the gateway; `install` reports a log exporter that sends content elsewhere.
- The end-to-end check asserts each tool call's declared pair and hashes (it used to print the number of declared events), sends the log export through the gateway, checks the gateway's own log for leaks, and ignores a caller's `TRACEPARENT` (an unsampled one made Codex drop its spans). Fixtures captured from Codex 0.170.0 and 0.179.0, and scrubbed OTLP fixtures for the receiver's tests (`e2e/fixtures.py`).
