---
title: Security
description: How Undenia protects itself, and how to report a vulnerability.
---

Undenia is built as a security tool because it runs with elevated privileges and its log is sensitive.

## Sensor

- Open source, written in Rust, with no listening port.
- Runs as a system service that a user without administrator rights cannot stop, debug or modify.
- Records each of its stops and starts in the signed log. A stop it cannot record (process killed by an administrator, machine powered off) shows up as missing heartbeats and a declared gap.
- Keeps its signing key in hardware when available (TPM, Secure Enclave).

## Data

- Secrets (API keys, tokens, passwords) are masked at capture time.
- Large or sensitive content is stored separately and only its fingerprint is chained.
- Captured content is treated as inert data, never executed or interpreted.
- On the hosted platform, you can bring your own keys and your own storage bucket.

## Releases

- Signed updates, verified before installation.
- Reproducible builds, SLSA provenance, Sigstore signatures and a software bill of materials with every release.

## Report a vulnerability

Email **contact@undenia.com** with a description, reproduction steps, affected versions and the impact you observed. Do not open a public issue. We acknowledge reports within 48 hours, send an initial assessment within 7 days, and coordinate the fix and its disclosure with you.
