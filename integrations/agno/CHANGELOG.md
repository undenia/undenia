# Changelog

All notable changes to the Agno setup are documented here. Nothing here is published: the setup uses the OpenInference instrumentation of Agno and the OTLP receiver of `undenia-gateway`, and follows the gateway's versions. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Verified setup of Agno for undenia-gateway's OTLP receiver, with the example `examples/invoice_agent.py` (#80, design 0034).
- Fixtures captured from Agno 2.7.2 and 3.3.6 (tool call, streamed call, failed model call, failed tool call), with mapping checks and a replay through a real gateway that recomputes every hash.
- In-process, failure-isolation, live gateway and no-leak property tests; end-to-end check verified with both verifiers.
- CI workflow on the lowest, locked and latest releases, with a weekly capture that fails when the spans change and opens an issue.
