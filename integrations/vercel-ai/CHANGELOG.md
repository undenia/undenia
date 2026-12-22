# Changelog

All notable changes to `@undenia/ai-sdk` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Language model middleware (`undeniaMiddleware`, `Undenia.middleware`) for `wrapLanguageModel`: `llm.request` before each model call, `llm.response` when it ends, for generated and streamed calls; the streamed answer is assembled before hashing and hashes like the same generated answer (#67).
- Tool wrapper (`withUndenia`, `Undenia.tools`): `mcp.call` / `mcp.result` around each tool's `execute`, `server` = `ai-sdk:local` (or the `server` option), `call_id` = the AI SDK's tool call id; sync, async and streaming tools.
- `llm.response.tool_call_ids` links the model's tool calls to the `mcp.call` events.
- AI SDK 5, 6 and 7 (`LanguageModelV2`, `V3`, `V4`) with one middleware object.
- Agent identity: `providerOptions.undenia.agentId`, the `agentId` option, `defaultAgentId`.
- Edge entry point (`@undenia/ai-sdk/edge`, `edge-light` and `workerd` export conditions) with a `fetch` transport to `undenia-gateway`.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- Fixtures captured from AI SDK 5.0.0, 6.0.352 and 7.1.18; integration tests against the real AI SDK with a fake provider; property test proving no content leaks; end-to-end script through `undenia-gateway` covering the connector and the AI SDK's OpenTelemetry path; release workflow for npm with provenance.
