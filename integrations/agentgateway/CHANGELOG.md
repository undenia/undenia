# Changelog

All notable changes to the agentgateway setup are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `config/undenia-tracing.yaml`: agentgateway's spans of model calls and MCP
  tool calls sent to `undenia-gateway`'s OpenTelemetry receiver, the agent
  authenticated by agentgateway recorded as `declared_agent_id`, the gateway
  token in the `Authorization` header of the exports only (#75).
- `config/undenia-tracing-content.yaml`: the same with the content attributes
  the receiver reduces to SHA-256.
- `examples/otel`, `examples/chain` and `examples/compose`: agentgateway
  exporting to Undenia, and agentgateway chained in front of `undenia-gateway`
  (observed evidence, MCP policy, fail closed).
- Tests with the official agentgateway releases 1.4.1 (lowest), 1.8.1
  (locked) and the latest one: validation, both setups end to end with the
  export verified by both verifiers, no content in clear (property test),
  failure isolation, spans captured from the real binary.

### Changed

- Tool calls keep their hashes from agentgateway 1.5, name the MCP target as `server`, and failed tools and model calls are flagged by the gateway's receiver (#159).
