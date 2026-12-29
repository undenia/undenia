# Changelog

All notable changes to the Python SDK are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-29

### Added

- `Client.send_now()`: sends one declared event at once and tells whether the transport accepted it, for strict modes that must not proceed without evidence.

## [0.1.0] - 2026-12-16

### Added

- `undenia.jcs`: RFC 8785 canonicalization restricted to the evidence number model, strict parser for untrusted input.
- `undenia.chain`: event validation (SPEC.md §3), entry hashes, `ChainWriter`.
- `undenia.checkpoint`: Ed25519 checkpoints and key rotations, strict verification.
- `undenia.verify` and `undenia-verify-py`: streaming export verifier with the reference finding codes, `undenia-verify-report/1` JSON report and exit codes.
- `undenia.client`: declared LLM, MCP and approval events to the local sensor (Unix socket, named pipe) or the gateway (HTTPS), with hashing of sensitive content, bounded queue and retries.
- `undenia.integrations`: `trace_llm` and `trace_tool`.
- `undenia.verify`: events with `data.completeness` other than `"exhaustive"` (SPEC §6) are counted per sensor (`best_effort_events`) and reported with the informative finding `best_effort_capture` (severity `info`), which changes neither the status nor the exit code; `is_best_effort` helper.
