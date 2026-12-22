---
title: Evidence format
description: Summary of the Undenia Evidence Format, version 1.
---

This page summarizes the Undenia Evidence Format, version 1. The normative text is [`spec/SPEC.md`](https://github.com/undenia/undenia/blob/main/spec/SPEC.md) in the open source repository; every component that produces, stores or verifies evidence must follow it and pass its test vectors.

:::note[Status]
Draft 1 of the specification. It may still change before the first release.
:::

## Goals

1. Any deletion, insertion, reordering or modification of a recorded event is detectable by anyone holding the log and the sensor's public key.
2. Verification needs no trust in Undenia, the platform operator or the network.
3. Implementations in different languages produce byte-identical hashes.

## Primitives

| Purpose | Algorithm |
| --- | --- |
| Hash | SHA-256 |
| Signature | Ed25519 (RFC 8032) |
| Canonical encoding | JSON Canonicalization Scheme (RFC 8785) |
| Binary data in JSON | base64url without padding |
| Identifiers | UUID v7 |

## Events

An event is a JSON object with exactly these members: `v` (format version, `1`), `id`, `sensor`, `seq` (position in the sensor's chain, starting at 0, without gaps), `time` (RFC 3339 UTC with nanoseconds), `kind`, `agent` (`id` and `name`), `data` (payload specific to the kind) and `prev` (hash of the previous entry).

Ordering is defined by `seq` only; `time` is informational. Numbers are integers; decimal values are written as strings so that every language encodes them identically.

## The chain

```text
entry_hash(e) = SHA-256( "undenia/v1/entry" || 0x00 || JCS(e) )
```

Each event's `prev` is the `entry_hash` of the previous event. The first event of a sensor has 32 zero bytes as `prev`.

## Checkpoints

The sensor signs the head of its chain at least every 1,000 events or every 10 seconds when there is something new, and always at shutdown. A checkpoint contains the sensor, the sequence number, the head hash, the time, the public key and the Ed25519 signature. A verifier rejects a checkpoint that goes backwards or that disagrees with an earlier checkpoint at the same sequence number (fork detection).

The sensor's private key should live in hardware (TPM 2.0, Secure Enclave or the OS keystore) and never leaves the host.

## Event kinds

| Kind | What it records |
| --- | --- |
| `process.exec`, `process.exit` | A process started (path, arguments, user, directory) or exited (code) |
| `file.open`, `file.write`, `file.delete`, `file.rename` | File access |
| `net.connect` | Outgoing connection: protocol, destination address, port and host name when known |
| `llm.request`, `llm.response` | Exchange with a model: provider, model, tokens, and the hash of the body, stored separately |
| `mcp.call`, `mcp.result` | MCP tool call and result, by hash |
| `approval.requested`, `approval.decided` | Human approval of an action |
| `sensor.started`, `sensor.stopped` | Sensor lifecycle: version, host, operating system |
| `sensor.key_rotated` | New sensor key, signed by the previous key |
| `sensor.gap` | Events the sensor itself lost, and why |
| `sensor.health` | CPU, memory, buffer and send delay of the sensor |

New kinds can be added; verifiers accept unknown kinds and verify them like any other event.

## Export and verification

An export is a JSON Lines file in which each line is an event or a checkpoint. The verifier groups lines by sensor, checks every event and the chain, checks every checkpoint signature, and reports per sensor the sequence range, the number of events, the last signed sequence, every gap and any unsigned events at the end.

It exits with an error on any failure and always distinguishes:

- **tampered**: a hash or a signature does not match, or two checkpoints disagree;
- **incomplete**: events at the end are not covered by a signature yet, or a gap was declared.

## Anchoring

The platform groups checkpoints into a Merkle tree (RFC 6962) and anchors its root at least every hour with OpenTimestamps and an RFC 3161 timestamping authority, and optionally with an eIDAS qualified timestamp. Proofs are exported next to the log in `anchors.jsonl`.

## Transport and versions

Components exchange events as Protobuf for efficiency, but hashes and signatures always use the JSON form above. The format version `v` changes only for incompatible changes; the platform accepts the current and the previous version.
