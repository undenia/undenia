# Changelog

All notable changes to `openai-agents-undenia` (and to `@undenia/openai-agents`, released with the same version, see [`js/CHANGELOG.md`](js/CHANGELOG.md)) are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaTracingProcessor`, an OpenAI Agents SDK tracing processor that declares `llm.request` / `llm.response` for every generation, response, transcription and speech span, and `mcp.call` / `mcp.result` for every function tool, MCP tool and MCP tool listing (#55).
- Agent identity from the enclosing agent span, then the workflow name.
- Handoffs (`handoff_from`, `handoff_to`) and guardrails (`guardrails`, `guardrail_triggered`) carried on the next events of the trace; a guardrail tripwire is also declared as `approval.decided` with decision `denied`.
- `content_withheld: true` when the run uses `trace_include_sensitive_data=False`; `response_missing` / `result_missing` when a call produced nothing.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- `install()` and `processor_from_env()` (`UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_OPENAI_AGENTS_AGENT_FROM`, `UNDENIA_OPENAI_AGENTS_DEFAULT_AGENT`).
- `build_events` and `guardrail_approval`, the mapping on recorded spans.
- Strict mode (#109). Python: `processor.run_hooks()` returns `StrictRunHooks` for `Runner.run(..., hooks=...)`, which declare each model call and tool call before it runs and raise `UndeniaStrictModeError` when Undenia does not accept the declaration within `strict_timeout` seconds (`UNDENIA_OPENAI_AGENTS_STRICT`, `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT`). The processor then declares only the response half, so no call is recorded twice. JavaScript: a model wrapper (`processor.wrapModel()`, `processor.modelProvider()`), since the JavaScript SDK does not await its run hooks; see [`js/CHANGELOG.md`](js/CHANGELOG.md).
- Quickstart example tested in CI, end-to-end script through `undenia-gateway`, overhead benchmark, release workflow for PyPI and npm.

### Fixed

- Python: `close()` / `shutdown()` and `flush()` / `force_flush()` now also wait for clients evicted by `max_clients` that were still being flushed on a background thread, and `stats` keeps counting their events meanwhile. Before, events of an agent evicted just before exit could be lost and `stats.sent` could be short (#145).
- Python tests: no more timing-dependent tests; they wait on flush, close and transport signals instead of sleeping or measuring durations (#145).
