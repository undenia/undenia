# Changelog

All notable changes to `@undenia/langchain` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaCallbackHandler`, a LangChain.js callback handler that declares `llm.request` / `llm.response` for every chat model and LLM run and `mcp.call` / `mcp.result` for every tool run, with the same mapping and hashes as the Python package (#53).
- `undeniaConfig()`, `defaultHandler()`, `handlerFromEnv()` and `withMcpServer()`.
- Tests against LangChain.js and LangGraph.js with fake chat models, parity with the Python fixtures, a property test for content leaks, and a release workflow for npm with provenance.

### Added

- Strict mode (`strict: true`, `strictTimeoutMs`, `UNDENIA_LANGCHAIN_STRICT`): each model and tool call is declared with the SDK's `Client.sendNow()` before it starts, and `UndeniaUnavailableError` is thrown (LangChain `raiseError`) so the call is not made when Undenia does not accept it; `strictDeclared` / `strictRefused` counters (#108). Needs `@undenia/sdk` 0.2.0.
