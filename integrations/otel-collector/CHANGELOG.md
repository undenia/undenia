# Changelog

All notable changes to the OpenTelemetry Collector setup are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `config/undenia.yaml`: a `traces/undenia` pipeline for an existing OpenTelemetry Collector that keeps only the spans `undenia-gateway` maps (`filter` processor, kept in sync with the receiver by a test), batches them and sends them with the `otlphttp` exporter and the gateway token to `POST /v1/otlp/traces`, with a bounded retry queue (#61).
- `config/undenia-whole-traces.yaml`: overlay that forwards whole traces containing a GenAI span (tail sampling that keeps every such trace), `config/standalone.yaml` for teams without a Collector, Helm values for the official chart and a Docker Compose example.
- Tests with the official `otelcol-contrib` 0.146.1 and 0.167.0 (binary and image): configuration validation, rendered Helm chart, fixture of what the Collector forwards, no-leak property test, failure isolation, and an end-to-end check through `undenia-gateway` with both verifiers; CI workflow with a weekly canary on the latest release.

### Changed

- The filter also keeps spans with `traceloop.span.kind` (OpenLLMetry's MCP tool calls) (#159).
