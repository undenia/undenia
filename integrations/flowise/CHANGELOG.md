# Changelog

All notable changes to the Flowise setup are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Verified setup for Flowise through `undenia-gateway`: model calls and MCP tool calls (#87, design 0043).
- End-to-end check with the official image 3.1.0, 3.1.4 and latest, verified with both verifiers, and a no-leak property test. Runs weekly and opens an issue when it fails.
