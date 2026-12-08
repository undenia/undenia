# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Repository structure, governance and contribution guidelines.
- Evidence format draft 3 (`spec/SPEC.md`) and its reference implementation, the `undenia-format` crate. Draft 3 adds the `sensor.tamper` kind, the ingestion semantics (hello, acknowledgements, retransmission, fork), `BatchAck.has_stored` and HTTPS enrolment.
- `undenia-format`: `CheckpointSigner`, `Checkpoint::sign_with`, `ChainWriter::checkpoint_with` and `UnsignedCheckpoint`, to sign checkpoints with a key that never enters the process (TPM, Secure Enclave, OS keystore); the signature is verified before the checkpoint is returned.
- Verification: keys files version 2 with validity periods (`retired_key`), signed range removed between segments reported as tampered (`unexplained_deletion`), platform receipts (`receipts.jsonl`, `undenia-verify --receipts --platform-key`).
- `undenia-sensor enroll`: obtains the mTLS client certificate with a single-use token and a proof of possession of the signing key (vector `spec/vectors/enroll-proof.json`).
- Test vectors for every implementation of the format (`spec/vectors/`).
- `undenia-verify`, the offline verifier, and its WebAssembly build.
