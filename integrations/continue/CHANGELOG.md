# Changelog

All notable changes to the Continue setup are documented here. Nothing here is published: the setup is a configuration file and follows the versions of `undenia-gateway`. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Configuration file that sends Continue's model calls and MCP tool calls through undenia-gateway (#84, design 0037).
- End-to-end check with Continue's command line 1.5.40, 1.5.47 and latest, verified with both verifiers, and a no-leak property test. Runs weekly and opens an issue when it fails.
