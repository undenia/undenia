# Changelog

All notable changes to the Docker MCP Gateway setup are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Verified setup for Docker MCP Gateway through `undenia-gateway`, over HTTP and stdio (#91, design 0042).
- End-to-end check with the official image 0.40.4, 0.44.3 and latest, verified with both verifiers, and a no-leak property test. Runs weekly and opens an issue when it fails.
