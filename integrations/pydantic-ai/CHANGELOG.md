# Changelog

All notable changes to `undenia-pydantic-ai` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `instrument()`: sends the OpenTelemetry spans of every Pydantic AI agent to undenia-gateway's OTLP receiver (`/v1/otlp/traces`), with the gateway token in the `Authorization` header, gzip, a bounded queue and timeouts, always-on sampling and content capture on; configured from `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` / `UNDENIA_CLIENT_KEY` (#64).
- `AgentNameProcessor`: copies the agent name of a run onto every span started inside it, so calls keep their agent whatever the export order (Pydantic AI 1.0 to 1.73), and reads Pydantic AI 1.0's `agent_name`.
- `CountingExporter` and `Instrumentation.stats()`: spans exported and lost, errors counted and never raised.
- Example apps, end-to-end check through a real gateway with both verifiers, fixtures captured from Pydantic AI 1.0.0, 1.107.12 and 2.83.0, CI workflow with a weekly canary, release workflow for PyPI.
