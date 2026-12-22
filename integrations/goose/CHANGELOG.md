# Changelog

All notable changes to the Goose setup (`integrations/goose`) are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Nothing here is published as a package: the setup is configuration, and this log follows the repository.

## [Unreleased]

### Added

- `setup_goose.py`: writes the `undenia` custom provider (OpenAI-compatible, base URL the gateway, key from `UNDENIA_TOKEN`), wraps stdio extensions with `undenia-gateway mcp-stdio`, points Streamable HTTP extensions at the gateway's `/mcp/<name>` proxy, optionally makes `undenia` the default provider (`--set-default`) and disables the extensions that run inside Goose (`--strict`); `check` lists what bypasses the gateway, `restore` puts back the previous `config.yaml` (#59).
- Example `config.yaml` and `custom_providers/undenia.json`.
- Recipe `undenia-audited`: the `undenia` provider and only audited extensions.
- End-to-end check with the real Goose CLI, headless, through `undenia-gateway` (stdio and Streamable HTTP extensions, a denied tool call, a rejected model call, Goose's built-in OpenAI provider, gateway down), export verified with both verifiers; CI on Goose 1.30.0, 1.64.0 and the latest release, weekly canary.
- Documentation page in English, French and Spanish.
