# Changelog

All notable changes to the Langflow setup are documented here. Nothing here is published: the setup uses Langflow's own provider, MCP and tracing settings with the proxies and the OTLP receiver of `undenia-gateway`, and follows the gateway's versions. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Verified setup of Langflow 1.13.3+ for undenia-gateway (#73, design 0026): OpenAI provider through the LLM proxy, MCP servers through the MCP proxy, and Langflow's Arize Phoenix tracer to the OTLP receiver with batch export.
- `examples/langflow.env` (the server's environment) and `examples/configure.py` (registers MCP servers and the provider through Langflow's API).
- Fixtures captured from Langflow 1.14.1 (model call, streamed call, failed model call, MCP and built-in tool calls, failed tool call), with mapping checks and a replay through a real gateway.
- Live tests against a real headless Langflow through a real gateway, a no-leak property test, failure isolation (slow, failing and unreachable receiver, batch and simple export), and an end-to-end check over TLS verified with both verifiers.
- CI workflow on the lowest, locked and latest releases, with a weekly re-capture that fails when Langflow changes its spans and opens an issue.
