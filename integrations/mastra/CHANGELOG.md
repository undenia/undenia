# Changelog

All notable changes to `@undenia/mastra` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaExporter`, a Mastra observability exporter (`@mastra/observability`) on `@undenia/sdk/node`: one `llm.request` / `llm.response` pair per model provider call (`model_inference` spans, `model_step` on Mastra releases without them) and one `mcp.call` / `mcp.result` pair per tool call (Mastra tools as `mastra:local`, MCP tools with their server, provider-run tools as `mastra:provider`), with the workflow and step as extra members; agent identity from the enclosing agent run, then the workflow (#68).
- `buildEvents`, the mapping on recorded spans.
- Supports `@mastra/core` 1.0.0 to 1.x (tested on 1.0.0 and 1.91.0); Node.js 22 or newer.
