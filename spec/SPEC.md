# Undenia Evidence Format — version 1

Status: Draft 1 (normative). Every Undenia component that produces, stores, or verifies evidence MUST follow this document and MUST pass the test vectors in `vectors/`.

The key words MUST, MUST NOT, SHOULD, and MAY are to be interpreted as described in RFC 2119.

## 1. Goals

1. Any deletion, insertion, reordering, or modification of a recorded event is detectable by anyone holding the log and the sensor's public key.
2. Verification needs no trust in Undenia, the platform operator, or the network.
3. Implementations in different languages produce byte-identical hashes.

## 2. Primitives

| Purpose | Algorithm |
| --- | --- |
| Hash | SHA-256 (FIPS 180-4) |
| Signature | Ed25519 (RFC 8032), pure, no prehash |
| Canonical encoding | JSON Canonicalization Scheme (RFC 8785, "JCS") |
| Binary in JSON | base64url without padding (RFC 4648 §5) |
| Identifiers | UUID v7 (RFC 9562), lowercase hyphenated string |

Hashes and keys are always 32 bytes. Signatures are always 64 bytes.

## 3. Event

An event is a JSON object with exactly these members:

| Member | Type | Rules |
| --- | --- | --- |
| `v` | integer | Format version. MUST be `1`. |
| `id` | string | UUID v7 of the event. |
| `sensor` | string | UUID v7 of the sensor that recorded the event. |
| `seq` | integer | Position in the sensor's chain. First event is `0`. Strictly +1 per event, no gaps. Range 0 … 2^53−1. |
| `time` | string | Observation time, RFC 3339 UTC with exactly 9 fractional digits and `Z`, e.g. `2026-12-08T16:21:00.000000000Z`. |
| `kind` | string | Event type from §6. |
| `agent` | object | `{ "id": string, "name": string }`. `id` is stable per agent; `name` MAY be empty. |
| `data` | object | Kind-specific payload (§6). Unknown members MUST be preserved by every component. |
| `prev` | string | base64url of the previous entry hash. For `seq = 0`, 32 zero bytes. |

Rules:

- Producers MUST NOT emit members other than those listed. Verifiers MUST reject events with missing or extra top-level members.
- Numbers in `data` MUST be integers within ±(2^53−1). Floating-point values MUST be encoded as strings. This keeps JCS output identical across languages.
- Strings MUST be valid UTF-8. Producers SHOULD truncate `data` string values longer than 64 KiB and set `data.truncated = true`.
- `time` is informational. Ordering is defined by `seq` only.

## 4. Chain

```
entry_hash(e) = SHA-256( "undenia/v1/entry" || 0x00 || JCS(e) )
```

`JCS(e)` is the RFC 8785 serialization of the whole event, including `prev`. The ASCII prefix and the zero byte provide domain separation.

A sequence of events `e0 … en` from one sensor is a valid chain when, for every `i`:

- `ei.sensor` is the same for all events;
- `ei.seq = i` (or `= s + i` for a segment starting at `s`, see §7);
- `e0.prev` is 32 zero bytes when the segment starts at `seq = 0`;
- `ei.prev = entry_hash(e(i−1))` for `i > 0`.

## 5. Checkpoints

A sensor signs its chain head periodically: at least every 1,000 events or every 10 seconds when at least one new event exists, and always at shutdown.

```json
{
  "v": 1,
  "type": "checkpoint",
  "sensor": "<uuid>",
  "seq": 41,
  "head": "<base64url entry_hash of event seq 41>",
  "time": "2026-12-08T16:21:10.000000000Z",
  "key": "<base64url Ed25519 public key>",
  "sig": "<base64url signature>"
}
```

```
sig = Ed25519-Sign( sk, "undenia/v1/checkpoint" || 0x00 || JCS(checkpoint without "sig") )
```

Rules:

- `key` MUST match a public key registered for `sensor`. Key registration and rotation are recorded as `sensor.key_rotated` events signed by the previous key (§6).
- The sensor private key SHOULD live in a hardware-backed store (TPM 2.0, Secure Enclave, or OS keystore) and MUST NOT leave the host.
- Verifiers MUST reject a checkpoint whose `seq` is lower than a previously verified checkpoint for the same sensor and key, or whose `head` disagrees with a previously verified checkpoint at the same `seq` (fork detection).

## 6. Event kinds

| Kind | `data` members (minimum) |
| --- | --- |
| `process.exec` | `pid`, `ppid`, `path`, `argv` (array of strings), `uid`, `cwd` |
| `process.exit` | `pid`, `code` |
| `file.open` / `file.write` / `file.delete` / `file.rename` | `pid`, `path`, `new_path` (rename only) |
| `net.connect` | `pid`, `proto`, `dst_ip`, `dst_port`, `dst_host` (if known) |
| `llm.request` / `llm.response` | `provider`, `model`, `request_id`, `body_sha256` (base64url), `tokens_in`, `tokens_out`; bodies stored separately, referenced by hash |
| `mcp.call` / `mcp.result` | `server`, `tool`, `call_id`, `args_sha256`, `result_sha256` |
| `approval.requested` / `approval.decided` | `request_id`, `action`, `approver`, `decision` |
| `sensor.started` / `sensor.stopped` | `version`, `host`, `os` |
| `sensor.key_rotated` | `old_key`, `new_key`, `sig_by_old` |
| `sensor.gap` | `from_seq`, `to_seq`, `reason` — the sensor itself records lost events (buffer overflow, crash) |
| `sensor.health` | `cpu_pct_x100`, `rss_bytes`, `buffer_bytes`, `send_lag_ms` |

New kinds MAY be added in minor revisions. Verifiers MUST accept unknown kinds and verify them like any other event.

Large or sensitive content (prompts, file contents) is never placed inline: only its SHA-256 is chained, and the content is stored as a separate blob. This lets a customer delete personal data (GDPR erasure) without breaking the chain.

## 7. Segments, export, and verification

An export is a JSON Lines file. Each line is either an event or a checkpoint. A verifier:

1. Groups lines by `sensor`.
2. Checks every event against §3 and the chain rules of §4. A segment MAY start at `seq = s > 0` if the export also contains a checkpoint at `s − 1`; `e_s.prev` MUST then equal that checkpoint's `head`.
3. Checks every checkpoint signature (§5) and that `head` equals the computed entry hash at that `seq`.
4. Reports, per sensor: first and last `seq`, number of events, last signed `seq`, every gap, every `sensor.gap` event, and any events after the last checkpoint (unsigned tail).

The verifier exits non-zero on any failure. Its output MUST distinguish "tampered" (hash or signature mismatch, fork) from "incomplete" (unsigned tail, declared gap).

## 8. Anchoring

The platform groups checkpoints into a Merkle tree (RFC 6962 hashing, leaf = `entry_hash` of the checkpoint's canonical form with the prefix `undenia/v1/anchor-leaf`). The root is anchored at least hourly with OpenTimestamps and RFC 3161, and per customer option with an eIDAS qualified timestamp. Anchoring proofs are exported next to the log in `anchors.jsonl`.

## 9. Transport

Between components, events travel as Protobuf (`proto/undenia/v1/event.proto`) for efficiency. The Protobuf form is a transport only: hashing and signatures always use the JSON form defined above. Converting Protobuf to JSON MUST be lossless.

## 10. Versioning

`v` changes only for incompatible changes. The platform accepts the current and the previous major version. Additive changes (new kinds, new optional `data` members) do not change `v`.
