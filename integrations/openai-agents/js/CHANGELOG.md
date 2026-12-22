# Changelog

All notable changes to `@undenia/openai-agents` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/). It is released together with the Python package `openai-agents-undenia`, with the same version.

## [Unreleased]

### Added

- `UndeniaTracingProcessor` for `@openai/agents` (`addTraceProcessor`), on `@undenia/sdk/node`: the same mapping as the Python processor (#55).
- `buildEvents` and `guardrailApproval`, the mapping on recorded spans.
