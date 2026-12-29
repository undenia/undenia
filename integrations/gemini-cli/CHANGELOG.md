# Changelog

All notable changes to the Gemini CLI setup (`integrations/gemini-cli`) are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Nothing here is published as a package: the setup is configuration, and this log follows the repository.

## [Unreleased]

### Added

- With `--otel`, built-in tool calls are recorded once each as declared `mcp.call` / `mcp.result` (`server: gemini-cli:local`) and `llm_call` spans as declared model calls with model and tokens, by the gateway's new Gemini CLI receiver table; model calls through the generic upstream now carry `model`, `stream` and token counts (Gemini dialect); telemetry over OTLP/HTTP to `<gateway>/v1/otlp` works and metrics no longer fail. The end-to-end check asserts all of it (new OTLP/HTTP session with `logPrompts` on), and the fixtures were re-captured (#151).

- `setup_gemini.py` (standard library only): selects the Gemini API key authentication so that, with `GOOGLE_GEMINI_BASE_URL` at the gateway's generic Gemini upstream and the gateway token in `GEMINI_API_KEY`, every model call goes through `undenia-gateway`; wraps stdio MCP servers and points remote servers at the gateway's `/mcp/<name>` proxy with the entries of `undenia-gateway mcp-config --client gemini`, removing upstream credentials; turns on environment variable redaction, turns off usage statistics and prompts in telemetry; with `--otel` sends Gemini CLI's traces and logs to the gateway's OTLP/gRPC receiver; `check` lists what bypasses the gateway (user and system settings, environment), `restore` puts back the previous `settings.json` (#70).
- Example user `settings.json` and administrator system settings (authentication and MCP servers enforced, `mcp.allowed`).
- End-to-end check with the real Gemini CLI, headless (`gemini -p`), through `undenia-gateway` against a fake Gemini API: built-in shell and file tools, stdio and Streamable HTTP MCP servers, a denied tool call, a rejected model call, telemetry content with `logPrompts` off and on, telemetry down, system settings, gateway down; export verified with both verifiers. CI on Gemini CLI 0.70.0, 0.74.1 and the latest release, weekly canary.
- Documentation page in English, French and Spanish.
