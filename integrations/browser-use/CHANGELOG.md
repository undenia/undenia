# Changelog

All notable changes to the browser-use setup are documented here. Nothing here is published: the setup is configuration and follows the versions of `undenia-gateway`. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Setup that sends the model calls and tool calls of browser-use agents to undenia-gateway's OpenTelemetry receiver (#89, design 0039).
- End-to-end check in a real browser with browser-use 1.0.0, 1.0.12 and latest, verified with both verifiers, and a no-leak property test. Runs weekly and opens an issue when it fails.
