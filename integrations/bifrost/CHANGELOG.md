# Changelog

All notable changes to the Bifrost setup are documented here. Nothing here is published: the setup is configuration and follows the versions of `undenia-gateway`. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Configuration that sends the model calls and MCP tool calls of Bifrost to undenia-gateway's OpenTelemetry receiver, under the caller's virtual key (#90, design 0040).
- End-to-end check with the official image of Bifrost 2.0.0, 2.10.0 and latest, verified with both verifiers, and a no-leak property test. Runs weekly and opens an issue when it fails.
