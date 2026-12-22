# Changelog

All notable changes to `@undenia/sdk` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-22

### Added

- `Client.sendNow(kind, data, { timeoutMs, signal })` for strict modes: same envelope and sanitizing as `emit()`, outside the queue, one attempt, resolves only when the sensor or the gateway accepted the event and rejects with a `TransportError` otherwise, within `timeoutMs` (default 2,000 ms, `DEFAULT_SEND_NOW_TIMEOUT_MS`). Same contract as the Python SDK's `Client.send_now()`.
- `Transport.send()` takes an optional `{ signal }`; the Unix socket, named pipe and HTTPS transports abort the delivery when it fires.

## [0.1.0]

### Added

- Strict RFC 8785 parser and canonicalizer for the evidence number model.
- Event validation (SPEC.md §3), entry hashes and `ChainWriter`.
- Ed25519 checkpoints and key rotations (WebCrypto, `@noble/ed25519` fallback), strict verification.
- Streaming export verifier for Node.js and browsers with the reference finding codes, `undenia-verify-report/1` JSON report and exit codes; `undenia-verify-js` CLI.
- Declared-event `Client` with Node.js transports (Unix socket, named pipe, HTTPS with TLS 1.3), hashing of sensitive content, bounded queue and retries.
- `traceLlm` and `traceTool` helpers.
- Verifier: events with `data.completeness` other than `"exhaustive"` (SPEC §6) are counted per sensor (`best_effort_events`) and reported with the informative finding `best_effort_capture` (severity `info`), which changes neither the status nor the exit code; `isBestEffort` helper.
