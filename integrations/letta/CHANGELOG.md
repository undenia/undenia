# Changelog

All notable changes to the Letta setup are documented here. Nothing here is published: the setup is two commands and follows the versions of `undenia-gateway`. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Setup that sends the model calls and MCP tool calls of Letta Code agents through undenia-gateway (#83, design 0038).
- End-to-end check with Letta Code 0.32.0, 0.34.129 and latest, verified with both verifiers, and a no-leak property test. Runs weekly and opens an issue when it fails.
