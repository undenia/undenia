# Changelog

All notable changes to `dspy-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaCallback`, a DSPy callback that declares `llm.request` / `llm.response` for every language model call and `mcp.call` / `mcp.result` for every tool call, those made from code in a DSPy interpreter included (#82).
- `enable()` and `disable()`, which turn the connector on from the environment and keep the callbacks already in place.
- Answers taken from DSPy's cache marked `cached: true`, with no token counted.
- `models=False`, to record the tools only when another connector already records the model calls.
- `connector_dropped`: the number of events that could not be sent, chained in the following events.
- Fixtures recorded from DSPy 3.0.0 and 3.5.1, integration tests with real programs, end-to-end script through `undenia-gateway`, release workflow for PyPI.
