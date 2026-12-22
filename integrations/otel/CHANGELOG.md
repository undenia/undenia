# Changelog

All notable changes to the OpenTelemetry GenAI receiver are documented here. The receiver ships inside `undenia-gateway` and follows its versions. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `POST /v1/otlp/traces` on the gateway's agent listener, behind the gateway token: OTLP/HTTP protobuf and JSON, gzip, body, decompressed-size, span-count and per-token span-rate limits, OTLP responses (`partial_success`, `google.rpc.Status`, `Retry-After`) (#51).
- Mapping tables for the OpenTelemetry GenAI semantic conventions (semconv 1.26 to the standalone releases, OpenLLMetry attributes), OpenInference and the Vercel AI SDK `ai.*` telemetry: model calls become `llm.request` + `llm.response`, tool calls `mcp.call` + `mcp.result`; agent spans name `declared_agent_id`.
- Content hashed at reception (documented form, reproducible with the Python SDK's `content_sha256`), `otlp.content: reject` to refuse spans that carry content.
- Innermost-call rule for wrapper spans and per-token skipping of retried spans.
- Fixtures captured from OpenTelemetry Python (openai-v2), Pydantic AI, OpenInference and the Vercel AI SDK; end-to-end check with both verifiers; CI workflow with a weekly canary.
