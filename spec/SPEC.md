# Undenia Evidence Format — version 1

Status: Draft 3 (normative). Every Undenia component that produces, stores, or verifies evidence MUST follow this document and MUST pass the test vectors in `vectors/`.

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
| Binary in JSON | base64url without padding (RFC 4648 §5); padding, the standard alphabet and non-zero trailing bits are rejected, so each value has exactly one encoding |
| Identifiers | UUID v7 (RFC 9562), lowercase hyphenated string; version `7` and variant `10` are checked |

Hashes and keys are always 32 bytes. Signatures are always 64 bytes.

## 3. Event

An event is a JSON object with exactly these members:

| Member | Type | Rules |
| --- | --- | --- |
| `v` | integer | Format version. MUST be `1`. |
| `id` | string | UUID v7 of the event. |
| `sensor` | string | UUID v7 of the sensor that recorded the event. |
| `seq` | integer | Position in the sensor's chain. First event is `0`. Strictly +1 per event, no gaps. Range 0 … 2^53−1. |
| `time` | string | Observation time, RFC 3339 UTC with exactly 9 fractional digits and `Z`, e.g. `2026-12-08T16:21:00.000000000Z`. The date MUST exist; leap seconds (`:60`) are not allowed. |
| `kind` | string | Event type from §6: 1 to 64 bytes, dot-separated non-empty segments of `a-z`, `0-9`, `_` and `-`. |
| `agent` | object | Exactly `{ "id": string, "name": string }`. `id` is stable per agent, 1 to 256 bytes; `name` MAY be empty, at most 1,024 bytes. No other members. |
| `data` | object | Kind-specific payload (§6). Unknown members MUST be preserved by every component. The optional member `completeness` (§6) says whether the capture that produced the event can miss events. |
| `prev` | string | base64url of the previous entry hash. For `seq = 0`, 32 zero bytes. |

Rules:

- Producers MUST NOT emit members other than those listed. Verifiers MUST reject events with missing or extra top-level members.
- Numbers in `data` MUST be integers within ±(2^53−1). Floating-point values MUST be encoded as strings. This keeps JCS output identical across languages.
- Strings MUST be valid UTF-8. Producers SHOULD truncate `data` string values longer than 64 KiB and set `data.truncated = true`.
- `time` is informational. Ordering is defined by `seq` only.

Parsing rules for every line (event or checkpoint). They make sure that all implementations read an untrusted line identically; a line that breaks one of them is invalid:

- The line is one JSON text (RFC 8259) encoded in UTF-8. Strings with unpaired surrogate escapes (`"\ud800"`) are invalid.
- An object MUST NOT contain the same member name twice, at any depth, including names that differ only by escaping (`"a"` and `"\u0061"`).
- Every number, anywhere in the line, MUST be an integer within ±(2^53−1) written without fraction or exponent. `1.0`, `1e2` and `-0` are invalid.
- Arrays and objects MUST NOT be nested more than 64 levels deep (the event object itself is level 1).
- A line MUST NOT exceed 1 MiB (1,048,576 bytes) without its terminator, and the JCS form of an event MUST NOT exceed 1 MiB.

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

A checkpoint has exactly the members shown above; `type` is always `"checkpoint"`, `seq` follows the rules of the event `seq`, and `head`, `key` and `sig` are base64url of 32, 32 and 64 bytes. Lines with a `type` member are checkpoints; lines without one are events.

Rules:

- Verification MUST be strict (RFC 8032 §5.1.7 with the cofactorless equation, non-canonical `S` rejected, small-order public keys rejected), as `verify_strict` in `ed25519-dalek` 2.

- `key` MUST match a public key registered for `sensor`. Key registration and rotation are recorded as `sensor.key_rotated` events signed by the previous key (§6).
- A registered key has a validity period: the positions `from_seq … until_seq` it may sign. A key registered at enrolment starts at the first position the platform accepted; a key introduced by a rotation at `seq = r` starts at `r`, and the key it replaces ends at `r − 1`. The platform publishes these periods (keys file, §7). A checkpoint whose `seq` lies outside the period of its key is invalid, even when the rotation that retired the key is not in the export; the `sensor.key_rotated` event at `r` itself is checked against the period of the old key at `r − 1`.
- The key in force at position `c` is the key in force at the start of the chain (or segment), replaced by `new_key` at each `sensor.key_rotated` event with `seq ≤ c`. A checkpoint at `seq = c` MUST be signed by the key in force at `c`; in particular a checkpoint at the `seq` of a rotation event or later uses the new key. A key replaced by a rotation MUST NOT be accepted again for that sensor. After a hole in the chain (§7), the first checkpoint MAY be signed by the key in force before the hole or by a registered key.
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
| `mcp.call` / `mcp.result` | `server`, `tool`, `call_id`, `args_sha256` (call), `result_sha256` (result) |
| `approval.requested` / `approval.decided` | `request_id`, `action`, `approver`, `decision` |
| `sensor.started` / `sensor.stopped` | `version`, `host`, `os`; optional `capture_mode`, `completeness` — see below |
| `sensor.key_rotated` | `old_key`, `new_key`, `sig_by_old` — see below |
| `sensor.gap` | `from_seq`, `to_seq`, `reason` — the sensor itself records lost events (buffer overflow, crash); see below |
| `sensor.health` | `cpu_pct_x100`, `rss_bytes`, `buffer_bytes`, `send_lag_ms`; optional `capture_mode`, `previous_capture_mode`, `capture_mode_reason`, `completeness` — see below |
| `sensor.tamper` | `action` (`"file"` or `"signal"`); for `file`: `pid`, `path`, `new_path` (rename only); for `signal`: `signal`, `sender_pid`, `target_pid` — see below |

New kinds MAY be added in minor revisions. Verifiers MUST accept unknown kinds and verify them like any other event.

`sensor.key_rotated`: `old_key` and `new_key` are base64url Ed25519 public keys and MUST differ; `sig_by_old` is base64url of

```
Ed25519-Sign( old_sk, "undenia/v1/key-rotation" || 0x00 || JCS({"new_key": …, "old_key": …, "sensor": <sensor uuid>}) )
```

`old_key` MUST be the key in force just before the rotation event. A verifier that pins registered keys accepts `new_key` without it being registered, because the old key authorized it.

`sensor.gap`: `from_seq ≤ to_seq ≤` the `seq` of the `sensor.gap` event, and `reason` is at most 1,024 bytes (e.g. `buffer_overflow`, `crash`). When the lost events had already received chain positions, `from_seq … to_seq` names those positions and the chain has a hole there: the event after the hole cannot be linked to its predecessor, and only a signed `sensor.gap` covering the hole (or an anchor, §7) keeps the export from being reported as tampered. When events were lost before receiving a position (for example in a kernel ring buffer), the chain has no hole: the sensor sets `from_seq = to_seq =` the `seq` of the `sensor.gap` event itself and MAY add `lost` (the number of lost events).

`sensor.tamper`: an attempt to stop or alter the sensor. With `action = "file"`, a process changed (wrote, deleted or renamed) a path the sensor protects (its configuration, keys, buffer, binary or service definition); `pid` is that process, `path` its target and `new_path` the destination of a rename; the event is attributed to the agent that owns the process. With `action = "signal"`, a process sent the sensor (`target_pid`) a signal that stops or suspends it; `signal` is the POSIX signal number (`1`, `2`, `3`, `6`, `9`, `15`, `19`, `20` on Linux), and an attempt to obtain terminate rights on the sensor process where signals do not exist (Windows) is recorded as `9`; the event is attributed to the agent that owns `sender_pid`, or to the sensor itself when the sender is not an agent. The sensor SHOULD make a `sensor.tamper` event durable before handling the next observation, as the next signal may stop it.

`capture_mode`: how the sensor observes the machine, for platforms where it can run in more than one mode. It is 1 to 32 characters among `a-z`, `0-9`, `+`, `-` and `_`. A sensor that reports it writes it in `sensor.started`, `sensor.stopped` and every `sensor.health` event. When the mode changes while the sensor runs, the sensor writes a `sensor.health` event at once with the new `capture_mode`, `previous_capture_mode` (the mode before, or `null` if none was reported) and `capture_mode_reason` (a short code of at most 64 characters, for example `driver_disconnected`). A verifier treats these members like any other `data` member; they let a reader know what the events between two `sensor.health` events could and could not have captured. Values on Windows:

| `capture_mode` | Meaning |
| --- | --- |
| `etw` | Event Tracing for Windows only. This is the mode of the released Windows installer. |
| `etw+minifilter` | ETW plus the optional `undenia-filter` minifilter driver (development builds only until the driver is signed for production). |

What the Windows sensor records in each mode (informative):

| Observation | `etw` | `etw+minifilter` adds |
| --- | --- | --- |
| `process.exec`, `process.exit` of agent processes | Yes (kernel process provider; the command line is read right after start, so a process that ends at once may report only its image path) | — |
| `file.open`, `file.write`, `file.delete`, `file.rename` by agent processes | Yes (kernel file provider; asynchronous, after the fact) | — |
| `net.connect` by agent processes | Yes (TCP connects, UDP destinations once per process and minute) | — |
| `llm.*`, `mcp.*`, `approval.*` from SDKs | Yes (named pipe) | — |
| `sensor.tamper` for a change to a protected path by an **agent** process | Yes, recorded after the change (not prevented) | Prevented, and recorded |
| `sensor.tamper` for a change to a protected path by a **non-agent** process (for example an administrator's shell) | No | Yes, and prevented |
| `sensor.tamper` with `action = "signal"` (attempt to terminate, suspend or write the memory of the sensor process) | No | Yes, and prevented |
| Changes to the service's registry keys by an administrator | No (the service DACL stops standard users only) | Prevented, and recorded as `sensor.tamper` with the key as `path` |
| Protection of the sensor's files before the service starts (boot) | ACLs only | Enforced by the driver from boot |

Values on macOS:

| `capture_mode` | Meaning |
| --- | --- |
| `userspace` | Public user-space interfaces only (libproc, kqueue, FSEvents), no restricted entitlement. This is the mode of the released macOS package. Best effort: see `completeness`. |
| `endpoint-security` | The Endpoint Security system extension (not shipped until Apple grants the `com.apple.developer.endpoint-security.client` entitlement). |

`completeness`: optional member of any event's `data`, a string. `"best_effort"` means that the capture that produced the event can **miss events without recording a `sensor.gap`** (for example a source that samples the process table periodically): the event is authentic, but the absence of an event proves nothing. `"exhaustive"` means that the source observes every occurrence or records what it loses as `sensor.gap`. When the member is absent, the producer makes no statement; existing sensors whose losses are recorded as `sensor.gap` (eBPF, ETW, Endpoint Security) omit it. Rules:

- A producer MUST set `completeness = "best_effort"` on every event it builds from a best-effort source (`process.*`, `file.*`, `net.connect`, `sensor.tamper`), and on `sensor.started`, `sensor.stopped` and `sensor.health` while such a capture mode is in force. Events reported by SDKs (`llm.*`, `mcp.*`, `approval.*`) carry it only if their source is itself best effort.
- A reader MUST treat any value other than the string `"exhaustive"` (another string, a non-string value) as `"best_effort"`.
- The member is covered by the hash chain like any other: it cannot be removed or changed without breaking the chain.
- Verifiers report it as information, never as a failure (§7): `best_effort_capture` does not change the status or the exit code. Consoles and reports MUST NOT present a chain whose events are best effort as a complete record of the activity (for example: a "partial capture" badge next to "verified").

What the macOS sensor records in each mode (informative):

| Observation | `userspace` | `endpoint-security` adds |
| --- | --- | --- |
| `process.exec` of agent processes | Yes, by sampling the process table (default every 500 ms, kqueue triggers an immediate sample on fork or exec of an agent process). A process that starts and ends between two samples is missed; a child whose parent ended first is reparented to launchd and is no longer attributed to the agent. Arguments and working directory are read after the start. | Every exec, synchronously, with its arguments |
| `process.exit` of agent processes | Yes for processes seen by a sample (kqueue gives the exit status) | Every exit |
| `file.open`, `file.write` by agent processes | Only files still open at a sample (FSEvents on the agents' working directories triggers an immediate sample) | Every open, write, create, truncate |
| `file.delete`, `file.rename` | No | Yes |
| `net.connect` by agent processes | Only TCP and connected UDP sockets still open at a sample; accepted connections are reported too | Nothing more (Endpoint Security has no network event) |
| `llm.*`, `mcp.*`, `approval.*` from SDKs | Yes (Unix socket) | — |
| `sensor.tamper` for a protected file | Only when an agent process holds it open for writing at a sample, after the fact | Denied (`AUTH`) and recorded, for any process |
| `sensor.tamper` with `action = "signal"` | No | Yes, and denied |
| Losses | Not countable: every event is `completeness = "best_effort"` | Recorded as `sensor.gap` |

Large or sensitive content (prompts, file contents) is never placed inline: only its SHA-256 is chained, and the content is stored as a separate blob. This lets a customer delete personal data (GDPR erasure) without breaking the chain.

## 7. Segments, export, and verification

An export is a JSON Lines file (`\n`-terminated; a `\r` before `\n` and blank lines are ignored). Each line is either an event or a checkpoint, preferably in its JCS form. Lines of different sensors MAY be interleaved, but the lines of one sensor MUST appear in this order:

- events in strictly increasing `seq`;
- a checkpoint after the event it signs, or immediately before the first event of a segment it anchors (the checkpoint at `s − 1` before the event at `s`);
- checkpoints in non-decreasing `seq`.

A verifier:

1. Groups lines by `sensor`.
2. Checks every event against §3 and the chain rules of §4. A segment MAY start at `seq = s > 0` if the export also contains a checkpoint at `s − 1`; `e_s.prev` MUST then equal that checkpoint's `head`.
3. Checks every checkpoint signature (§5) and that `head` equals the computed entry hash at that `seq`.
4. Reports, per sensor: first and last `seq`, number of events, last signed `seq`, every gap, every `sensor.gap` event, and any events after the last checkpoint (unsigned tail).

The verifier exits non-zero on any failure. Its output MUST distinguish "tampered" (hash or signature mismatch, fork) from "incomplete" (unsigned tail, declared gap). Precisely:

- **tampered** — something present is inconsistent: an invalid line; an event whose `prev` is not the entry hash of the event before it; a `seq` that does not increase; an invalid checkpoint signature; a key that is not registered (when keys are pinned), not in force, or used outside its validity period (`retired_key`); a checkpoint `head` that differs from the computed entry hash; two valid checkpoints with different heads at the same `seq` (fork); a checkpoint with a lower `seq` than one seen before (rollback); an invalid `sensor.key_rotated`; missing events (a hole in `seq`, including a segment that starts at `s > 0`) that neither an anchor checkpoint at the end of the hole nor a signed `sensor.gap` explains (`undeclared_gap`); a hole between two segments that no signed `sensor.gap` covers, even when the next segment starts at a valid checkpoint (`unexplained_deletion`: the remaining events are authentic, but a signed range was removed); or an export shorter than a platform receipt (see below).
- **incomplete** — nothing present is inconsistent, but evidence is missing: events not covered by any valid checkpoint (unsigned tail, or events before a hole); `sensor.gap` events (with the holes they cover); valid checkpoints whose events are absent from the export.
- **intact** — neither. "Intact" covers the exported range `first_seq … last_seq` of each sensor: cutting an export at a checkpoint boundary (at either end) can only be detected with information from outside the export: anchors (§8) or platform receipts (below).

Independently of the status, a verifier MUST report, per sensor, the number of events whose `data.completeness` is present and is not `"exhaustive"` (§6), and, when it is not zero, an informative finding `best_effort_capture` (severity `info`). Informative findings never change the status or the exit code: they say that what is present is authentic but that the capture that produced it may be partial.

An export that starts at `s > 0` with an anchor checkpoint at `s − 1` (for example after retention removed older events) is not a hole: nothing before `s` is claimed. A hole *between* two segments always means that someone removed signed events from the middle of the history; only a signed `sensor.gap` explains it.

**Platform receipts.** Next to an export, the platform MAY publish `receipts.jsonl`: one receipt per line, the platform's signed statement of what it stored for a sensor:

```json
{"v": 1, "type": "receipt", "sensor": "<uuid>", "last_seq": 41, "last_cp_seq": 40,
 "head": "<base64url entry_hash of event 41>", "time": "2026-12-08T16:21:10.000000000Z",
 "key": "<base64url platform Ed25519 key>", "sig": "<base64url>"}
```

```
sig = Ed25519-Sign( platform_sk, "undenia/v1/receipt" || 0x00 || JCS(receipt without "sig") )
```

`last_cp_seq ≤ last_seq`; members, encodings and parsing follow §2 and §3. The platform key is published out of band and pinned by the verifier (`undenia-verify --receipts receipts.jsonl --platform-key <base64url>`). With receipts, for each valid receipt: an export with no event of the sensor, or whose last event is before `last_seq`, or whose last signed position is before `last_cp_seq`, is **tampered** (`shorter_than_receipt`); an export whose event at `last_seq` has another entry hash than `head` is **tampered** (`receipt_mismatch`); a line that is not a receipt signed by the pinned key is **tampered** (`bad_receipt`). An export that goes beyond a receipt is normal (the receipt is older).

A `sensor.gap` event explains a hole only if it is itself covered by a valid checkpoint.

When the verifier is not given the registered keys, it checks signatures against the keys embedded in the export; it MUST then say that the keys were not pinned, because such a result proves consistency but not origin.

The registered keys are given as a keys file (JSON, version 2):

```json
{"v": 2, "sensors": {"<sensor uuid>": [
  {"key": "<base64url Ed25519 key>", "from_seq": 0, "until_seq": 41},
  {"key": "<base64url Ed25519 key>", "from_seq": 42, "until_seq": null}
]}}
```

`from_seq` and `until_seq` are inclusive; `until_seq = null` means the key is still in force. A key MAY appear more than once (several periods). With a keys file, a checkpoint signed by a listed key at a `seq` outside every period of that key is **tampered** (`retired_key`). A key introduced by a valid `sensor.key_rotated` event in the export is accepted from the rotation on without being listed (§6). Version 1 files, `{"sensors": {"<sensor uuid>": ["<key>", …]}}`, give no periods: every listed key is valid at every position. Verifiers MUST still read them but MUST say so in the report (`key_source = "pinned_legacy"`), because a key retired by a rotation that is absent from the export is then accepted.

The reference verifier `undenia-verify` exits with `0` (intact), `1` (incomplete), `2` (tampered) or `3` (input error: unreadable file, invalid keys file, empty export). Its JSON report format is `undenia-verify-report/1` (see `verifier/README.md`).

## 8. Anchoring

The platform groups checkpoints into a Merkle tree (RFC 6962 hashing, leaf = `entry_hash` of the checkpoint's canonical form with the prefix `undenia/v1/anchor-leaf`). The root is anchored at least hourly with OpenTimestamps and RFC 3161, and per customer option with an eIDAS qualified timestamp. Anchoring proofs are exported next to the log in `anchors.jsonl`.

Precisely:

```
anchor_leaf(cp) = SHA-256( "undenia/v1/anchor-leaf" || 0x00 || JCS(cp) )   (cp including "sig")
MTH({})         = SHA-256("")
MTH({d})        = SHA-256( 0x00 || d )
MTH(D[n])       = SHA-256( 0x01 || MTH(D[0:k]) || MTH(D[k:n]) ),  k = largest power of two < n
```

The leaf inputs `d` are the 32-byte `anchor_leaf` values, in the order chosen by the platform. An inclusion proof is `{ "leaf_index", "tree_size", "path": [base64url…], "root": base64url }` and is verified with the algorithm of RFC 9162 §2.1.3.2; proofs longer than 64 hashes are rejected. The format of `anchors.jsonl` (timestamp tokens per root) will be specified in a later draft.

## 9. Transport

Between components, events travel as Protobuf (`proto/undenia/v1/event.proto`) for efficiency. The Protobuf form is a transport only: hashing and signatures always use the JSON form defined above. Converting Protobuf to JSON MUST be lossless.

Ingestion (`undenia.v1.Ingest/Send`) is a bidirectional stream between one authenticated sensor (mTLS client certificate; a bearer token where the service allows it) and the service:

- Every `Batch` carries lines of the authenticated sensor only, in the order of §7. The service answers every batch, in order, with one `BatchAck`, or ends the stream with an error status; a rejected batch is not stored at all.
- A `Batch` with no events and no checkpoints is a **hello**. The service stores nothing and answers with its current position. A sensor sends a hello first on every stream and resumes with the event after the acknowledged position.
- `BatchAck.stored_seq` is the highest `seq` durably stored (WORM) for the sensor. `BatchAck.has_stored` is `true` when at least one event of the sensor is stored. Services MUST set it. Because Protobuf does not distinguish `0` from "absent", a client that receives `stored_seq = 0` with `has_stored = false` (nothing stored, or a service that predates `has_stored` and holds only event 0) MUST re-send from `seq = 0`; a client that receives `stored_seq > 0` MUST treat it as a position whatever `has_stored` says.
- A client that receives a position above its own chain head MUST stop sending: the service holds a chain the client does not know.
- A **retransmission** — an event whose `seq` is already stored and whose `entry_hash` equals the stored one — is accepted without being stored again, and acknowledged. An event whose `seq` is already stored with a different `entry_hash` is a **fork**: the batch is rejected as tampered (§7). Checkpoints follow §5: a checkpoint already stored is a retransmission; one that disagrees with a stored checkpoint or event at its `seq`, or that goes backwards, is rejected.
- A batch whose first new event does not follow the stored chain (`seq` gap or `prev` mismatch) is rejected; the sensor reconnects and resumes from the acknowledged position.

Enrolment is not part of the gRPC API, because a sensor has no client certificate yet. It is an HTTPS request (TLS 1.3, server authenticated) with a single-use, short-lived enrolment token issued by an administrator: the sensor sends the token, its sensor id, its Ed25519 public key (§5) and, optionally, a PKCS #10 certificate request and a signed checkpoint of events recorded before enrolment. The platform also requires a proof of possession of the signing key: `proof`, the base64url Ed25519 signature by that key of the 104-byte message `"undenia/v1/enroll-proof" || 0x00 || SHA-256(token, UTF-8) || sensor id (16 bytes, RFC 9562 order) || SHA-256(SubjectPublicKeyInfo DER of the certificate request)`, which binds the key to the token, the id and the TLS key of the certificate; it is verified before the token is consumed (vector: `vectors/enroll-proof.json`). The service consumes the token atomically (a second use fails), registers the key, and returns the credentials for ingestion (a client certificate issued from the CSR, and its CA, and/or a bearer token, shown only once) and the next `seq` it expects. The Community server implements it as `POST /v1/enroll` (see `community-server/README.md` and its OpenAPI document).

## 10. Versioning

`v` changes only for incompatible changes. The platform accepts the current and the previous major version. Additive changes (new kinds, new optional `data` members) do not change `v`.

## 11. Changes since draft 1

Clarifications made while writing the reference implementation (`rust/`), always choosing the stricter reading:

- §2, §3: one accepted encoding for base64url, UUIDs and `time`; size limits for `kind`, `agent`, lines and events; `agent` has exactly two members.
- §3: parsing rules for untrusted lines (no duplicate members, integers only everywhere, depth and size limits).
- §5: strict Ed25519 verification; exact checkpoint members; key in force at a position.
- §6: message signed by `sig_by_old`; meaning of `from_seq` and `to_seq` in `sensor.gap`; `mcp.call` and `mcp.result` members.
- §7: line order within an export; exact tampered / incomplete / intact classification; unpinned keys; exit codes.
- §8: exact anchor leaf and Merkle tree hashing, inclusion proof form.

Additions in draft 3 (compatible):

- §5, §7: validity periods of registered keys; keys file version 2; `retired_key`; version 1 keys files reported as `pinned_legacy`.
- §7: a hole between two segments that no signed `sensor.gap` covers is tampered (`unexplained_deletion`), even when the next segment starts at a valid checkpoint (it was incomplete in draft 2); platform receipts (`receipts.jsonl`) and the `shorter_than_receipt`, `receipt_mismatch` and `bad_receipt` findings.
- §6: kind `sensor.tamper`, already emitted by the sensors.
- §9: ingestion semantics (hello, acknowledgements, retransmission, fork); `BatchAck.has_stored`; enrolment over HTTPS with a single-use token and proof of possession of the signing key.
- §6: optional `capture_mode` in `sensor.started`, `sensor.stopped` and `sensor.health`, and `previous_capture_mode`, `capture_mode_reason` for a change of mode (Windows: `etw`, `etw+minifilter`; macOS: `userspace`, `endpoint-security`).
- §3, §6, §7: optional `data.completeness` (`"best_effort"` or `"exhaustive"`) on events from a capture that can miss events without recording a `sensor.gap`; verifiers count them per sensor and report the informative finding `best_effort_capture` (severity `info`), which changes neither the status nor the exit code.
