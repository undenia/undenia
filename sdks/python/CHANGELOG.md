# Changelog

All notable changes to the Python SDK are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `undenia.jcs`: RFC 8785 canonicalization restricted to the evidence number model, strict parser for untrusted input.
- `undenia.chain`: event validation (SPEC.md §3), entry hashes, `ChainWriter`.
- `undenia.checkpoint`: Ed25519 checkpoints and key rotations, strict verification.
- `undenia.verify` and `undenia-verify-py`: streaming export verifier with the reference finding codes, `undenia-verify-report/1` JSON report and exit codes.
- `undenia.client`: declared LLM, MCP and approval events to the local sensor (Unix socket, named pipe) or the gateway (HTTPS), with hashing of sensitive content, bounded queue and retries.
- `undenia.integrations`: `trace_llm` and `trace_tool`.
