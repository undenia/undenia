# Changelog

All notable changes to the smolagents setup are documented here. Nothing here is published: the setup uses the OpenInference instrumentation of smolagents and the OTLP receiver of `undenia-gateway`, and follows the gateway's versions. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Verified setup of smolagents for undenia-gateway's OTLP receiver, with the example `examples/invoice_agent.py` (#79, design 0033).
- Fixtures captured from smolagents 1.24.0 and 1.26.2 (tool call, streamed call, failed model call, failed tool call), with mapping checks and a replay through a real gateway that recomputes every hash.
- In-process, failure-isolation, live gateway and no-leak property tests; end-to-end check verified with both verifiers.
- CI workflow on the lowest, locked and latest releases, with a weekly capture that fails when the spans change and opens an issue.
