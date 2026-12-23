# Changelog

All notable changes to `undenia-agent-framework` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `instrument()`: sends the OpenTelemetry spans of every Microsoft Agent Framework agent to undenia-gateway's OTLP receiver (`/v1/otlp/traces`), with the gateway token in the `Authorization` header, gzip, a bounded queue and timeouts; joins the global tracer provider when one is set, else creates one; configured from `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` / `UNDENIA_CLIENT_KEY` (#63).
- `enable_agent_framework()`: Agent Framework's instrumentation and sensitive data on, and the latest GenAI conventions kept when `OTEL_SEMCONV_STABILITY_OPT_IN` is set for other libraries.
- `AgentIdentityProcessor`: copies the agent id and name of a run onto every span started inside it, so model and tool calls keep their agent whatever the export order.
- `CountingExporter` and `Instrumentation.stats()`: spans exported and lost, errors counted and never raised.
- Example apps (Python and .NET), end-to-end check through a real gateway with both verifiers, fixtures captured from Agent Framework for Python 1.0.0 and 1.29.0 (latest and baseline conventions) and for .NET 1.29.0, CI workflow with a weekly canary, release workflow for PyPI.
