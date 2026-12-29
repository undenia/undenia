# Changelog

All notable changes to the Aider setup are documented here. Nothing here is published: the setup is a configuration file and follows the versions of `undenia-gateway`. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Configuration file that sends Aider's model calls through undenia-gateway (#85, design 0036).
- End-to-end check with the real Aider 0.84.0, 0.86.2 and latest, verified with both verifiers, and a no-leak property test. Runs weekly and opens an issue when it fails.
