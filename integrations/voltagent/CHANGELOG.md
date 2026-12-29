# Changelog

All notable changes to the VoltAgent setup are documented here. Nothing here is published: the setup is a file to copy and uses the OTLP receiver of `undenia-gateway`, and follows the gateway's versions. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Verified setup of VoltAgent for undenia-gateway's OTLP receiver: `typescript/examples/undenia.ts` (`RecordedAgent`) and the example `invoice-agent.ts` (#81, design 0035).
- Failed tool calls are marked as failed, although VoltAgent hands them to the model as results.
- Fixtures captured from VoltAgent 2.0.0 and 2.11.1, with mapping checks and a replay through a real gateway that recomputes every hash.
- Failure-isolation, live gateway and no-leak property tests; end-to-end check verified with both verifiers.
- CI workflow on the lowest, locked and latest releases, with a weekly capture that fails when the spans change and opens an issue.
