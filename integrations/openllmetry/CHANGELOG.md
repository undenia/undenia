# Changelog

All notable changes to the OpenLLMetry setup are documented here. Nothing here is published: the setup uses OpenLLMetry's own spans and the OTLP receiver of `undenia-gateway`, and follows the gateway's versions. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Verified setup of OpenLLMetry (Traceloop SDK 0.56.1+) for undenia-gateway's OTLP receiver: `Traceloop.init(exporter=OTLPSpanExporter())` with the gateway token in a header, `@agent` naming the agent on every span (#77, design 0029).
- Example `examples/invoice_agent.py` (OpenAI client, `@tool`, `@agent`).
- Fixtures captured from OpenLLMetry's OpenAI (0.64.2, 0.56.1 and the pre-0.55 flattened attributes of 0.53.4), Anthropic, LangChain / LangGraph and MCP (mcp 1.x and 2.x) instrumentations with the receiver's capture harness (tool call, streamed call, failed model call, failed tool call), with mapping checks, a Python replay recomputing every hash and a Rust replay (`gateway/tests/otlp_openllmetry.rs`).
- In-process, failure-isolation, live gateway and no-leak property tests; end-to-end check through the gateway's LLM proxy and OTLP receiver, verified with both verifiers.
- CI workflow on the lowest, locked and latest releases, with a weekly re-capture of every instrumentation that fails when the spans change and opens an issue.

### Changed

- The gateway's receiver hashes `@tool` arguments and results, records MCP tool calls, keeps LangChain's tool call id and ignores LangGraph's run id (#159).
