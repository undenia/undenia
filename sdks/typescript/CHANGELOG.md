# Changelog

All notable changes to `@undenia/sdk` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Strict RFC 8785 parser and canonicalizer for the evidence number model.
- Event validation (SPEC.md §3), entry hashes and `ChainWriter`.
- Ed25519 checkpoints and key rotations (WebCrypto, `@noble/ed25519` fallback), strict verification.
- Streaming export verifier for Node.js and browsers with the reference finding codes, `undenia-verify-report/1` JSON report and exit codes; `undenia-verify-js` CLI.
- Declared-event `Client` with Node.js transports (Unix socket, named pipe, HTTPS with TLS 1.3), hashing of sensitive content, bounded queue and retries.
- `traceLlm` and `traceTool` helpers.
- Verifier: events with `data.completeness` other than `"exhaustive"` (SPEC §6) are counted per sensor (`best_effort_events`) and reported with the informative finding `best_effort_capture` (severity `info`), which changes neither the status nor the exit code; `isBestEffort` helper.
