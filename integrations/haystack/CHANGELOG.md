# Changelog

All notable changes to `undenia-haystack` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaTracer`, a Haystack tracer that declares `llm.request` / `llm.response` for every generator run and `mcp.call` / `mcp.result` for every tool call, in pipelines and in agents (#78).
- `enable()`, which turns the connector on from the environment and keeps the tracer already in place (OpenTelemetry, Datadog, Langfuse).
- Human confirmations of tool calls as `approval.decided`, with the Haystack releases that trace them (3.1 and newer).
- Strict mode (`strict`): a call that Undenia does not accept raises `UndeniaStrictModeError` and does not run.
- Content hashed without Haystack's content tracing, which can stay off.
- `connector_dropped`: the number of events that could not be sent, chained in the following events.
- Fixtures recorded from Haystack 2.30.0 and 3.6.0, integration tests with real pipelines and agents, end-to-end script through `undenia-gateway`, release workflow for PyPI.
