# Changelog

All notable changes to `n8n-nodes-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `Undenia` node for n8n: *Tool Call → Declare* (`mcp.call` / `mcp.result`), *Approval → Request* (`approval.requested`) and *Approval → Decide* (`approval.decided`), sent to `undenia-gateway` (`POST /v1/declared`) with SHA-256 hashes of arguments, results and approver identities only; background delivery by default, strict mode that waits and fails the node (#74).
- `Undenia Gateway API` credential (gateway URL, token, credential test).
- Template workflow and a Docker Compose example (n8n + `undenia-gateway`, OpenTelemetry traces on).
- Tested with n8n 1.123.111 and 2.50.18 (and the latest release weekly); Node.js 20.19 or newer.
