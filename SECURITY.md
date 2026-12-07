# Security policy

Undenia runs with elevated privileges and handles sensitive data, so we treat security reports as our top priority.

## Reporting a vulnerability

Email **security@undenia.com** (PGP key to be published). Please include a description, reproduction steps, affected versions and the impact you observed. Do not open a public issue.

- We acknowledge your report within 48 hours.
- We send an initial assessment within 7 days.
- We coordinate a fix and a disclosure date with you, and credit you unless you prefer otherwise.

## Safe harbor

We will not take legal action against research conducted in good faith that respects user privacy, avoids service disruption and gives us reasonable time to fix the issue before disclosure.

## Supported versions

Until 1.0, only the latest release receives security fixes.

## Supply chain

- Release binaries are built reproducibly: anyone can rebuild them and obtain identical bytes.
- Releases ship with SLSA provenance, a software bill of materials, and Sigstore signatures.
- Verify a release with `cosign verify-blob` before installing it (instructions will be published with the first release).
