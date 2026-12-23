# Changelog

All notable changes to `@undenia/openai-agents` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/). It is released together with the Python package `openai-agents-undenia`, with the same version.

## [Unreleased]

### Added

- `UndeniaTracingProcessor` for `@openai/agents` (`addTraceProcessor`), on `@undenia/sdk/node`: the same mapping as the Python processor (#55).
- `buildEvents` and `guardrailApproval`, the mapping on recorded spans.
- Strict mode (#109), on `Client.sendNow()` of `@undenia/sdk` 0.2: with `strict: true` or `UNDENIA_OPENAI_AGENTS_STRICT=true`, models wrapped with `processor.wrapModel(model)` or `processor.modelProvider(provider)` declare each model request before it is sent, and each tool call of a model answer before the runner sees it, and throw `UndeniaStrictModeError` when Undenia does not accept the declaration within `strictTimeoutMs` (`UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT`). The processor then declares only the response half, so no call is recorded twice. New counters `strictDeclared`, `strictRefused` and `strictUnmatched`; `llmRequestBefore`, `toolCallBefore`, `requestedToolCalls` and `responseOnly` for the mapping.
