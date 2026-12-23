# Changelog

All notable changes to the Strands Agents setup are documented here. Nothing here is published: the setup uses Strands' own OpenTelemetry telemetry and the OTLP receiver of `undenia-gateway`, and follows the gateway's versions. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed

- Latest conventions with Strands for Python before 1.51: tool arguments and results are now hashed from the messages of the tool span (receiver fallback, #150); the fixture checks, the gateway replay and the end-to-end check assert it.

### Added

- Verified setup of Strands Agents (Python 1.36+, TypeScript 1.20+) for undenia-gateway's OTLP receiver: Strands' own exporter with the gateway token in a header, and `trace_attributes` / `traceAttributes` naming the agent on every span (#65, design 0022).
- Examples in Python (`examples/invoice_agent.py`) and TypeScript (`typescript/examples/invoice-agent.ts`).
- Fixtures captured from Strands for Python 1.36.0 and 1.70.0 and for TypeScript 1.20.0 and 1.29.0, default and latest conventions (tool call, streamed call, failed model call, failed tool call), with mapping checks and a replay through a real gateway.
- In-process, failure-isolation (both languages), live gateway and no-leak property tests; end-to-end check through the gateway's LLM proxy and OTLP receiver, verified with both verifiers.
- CI workflow on the lowest, locked and latest releases, with a weekly re-capture that fails when Strands changes its spans and opens an issue.
