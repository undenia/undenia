# Verifier

Checks an Undenia export offline, without trusting Undenia: hash chain, sequence gaps, checkpoint signatures, key rotation and forks. It is a thin layer over the reference implementation in [`spec/rust`](../spec/rust) (`undenia-format`), so the command line and the browser give exactly the same answer.

## Layout

- `cli/` — the `undenia-verify` command (`clap`)
- `wasm/` — the same verifier compiled to WebAssembly for the public verification page

## Command line

```bash
cargo install --path verifier/cli      # from a clone of this repository
undenia-verify export.jsonl --keys keys.json
```

```text
undenia-verify <EXPORT> [--keys <KEYS_JSON>] [--json] [--max-findings <N>]
```

- `EXPORT` — the export (JSON Lines), or `-` for standard input. It is read line by line; lines over 1 MiB are rejected without being loaded.
- `--keys` — the sensors' registered public keys and the positions each may sign (SPEC §7):
  `{"v": 2, "sensors": {"<sensor uuid>": [{"key": "<base64url Ed25519 key>", "from_seq": 0, "until_seq": 41}, {"key": "…", "from_seq": 42, "until_seq": null}]}}`.
  A checkpoint signed by a listed key outside its period is **tampered** (`retired_key`), even when the export hides the rotation that retired the key. Version 1 files (`{"sensors": {"<uuid>": ["<key>", ...]}}`, no periods) are still read; the report then says `"key_source": "pinned_legacy"` and a retired key is only refused when its rotation is in the export.
  Without it, signatures are checked against the keys embedded in the export, which proves that the export is consistent but not who signed it. Auditors should always pass the keys. Keys introduced by a `sensor.key_rotated` event inside the export are accepted without being listed; list every key a sensor has used if the export may start after a rotation.
- `--receipts` and `--platform-key` — platform receipts (`receipts.jsonl`, SPEC §7) and the platform's public key (base64url), obtained out of band. An export that ends before what a receipt says was stored is **tampered** (`shorter_than_receipt`), even when it ends exactly at a checkpoint, which nothing inside an export can reveal.
- `--json` — print the report as JSON (format `undenia-verify-report/1`).
- `--max-findings` — how many findings to list (default 1000; all are counted).

| Exit code | Meaning |
| --- | --- |
| 0 | **intact** — every event is present, linked and signed by a key in force |
| 1 | **incomplete** — nothing was forged, but events are unsigned, declared lost, or missing between anchored segments |
| 2 | **tampered** — an event was modified, inserted, reordered or deleted, a signature is invalid or untrusted, or the sensor signed two histories (fork) |
| 3 | input error — unreadable file, invalid keys file, empty export, invalid arguments |

The exact rules are in [SPEC.md §7](../spec/SPEC.md). Try it on the test vectors:

```bash
undenia-verify spec/vectors/tampered-deleted.jsonl --keys spec/vectors/keys.json
```

```text
TAMPERED: the export was modified
First problem: the event at seq 6 is missing before line 8 and nothing signed explains it: deleted
...
```

### JSON report

```json
{
  "format": "undenia-verify-report/1",
  "status": "intact | incomplete | tampered",
  "key_source": "pinned | pinned_legacy | embedded",
  "lines": 12, "events": 10, "checkpoints": 2,
  "tampered_findings": 0, "incomplete_findings": 0,
  "sensors": [{
    "sensor": "<uuid>", "first_seq": 0, "last_seq": 9, "events": 10,
    "checkpoints": 2, "last_signed_seq": 9, "keys": ["<base64url>"],
    "segments": [{"from": 0, "to": 9}],
    "gaps": [{"from": 5, "to": 6, "kind": "anchored | declared | undeclared", "line": 8}],
    "declared_gaps": [{"from": 5, "to": 6, "reason": "buffer_overflow", "seq": 8, "line": 9, "signed": true}],
    "unsigned": [{"from": 5, "to": 9}],
    "best_effort_events": 0
  }],
  "findings": [{
    "severity": "tampered | incomplete | info", "code": "chain_broken",
    "line": 5, "sensor": "<uuid>", "seq": 4, "to_seq": null, "message": "..."
  }],
  "findings_omitted": 0
}
```

Finding codes — tampered: `malformed_line`, `line_too_long`, `chain_broken`, `out_of_order`, `undeclared_gap`, `bad_signature`, `untrusted_key`, `key_mismatch`, `retired_key`, `head_mismatch`, `fork`, `checkpoint_rollback`, `invalid_key_rotation`, `unexplained_deletion` (a signed range removed between two segments: the next one starts at a valid checkpoint but no signed `sensor.gap` explains the hole), `shorter_than_receipt`, `receipt_mismatch`, `bad_receipt`. Incomplete: `unsigned_events`, `declared_gap`, `missing_signed_events`, `malformed_gap_event`, `limit_reached`, `no_events`. Information (never changes the status or the exit code): `best_effort_capture` — events of the sensor carry `data.completeness` other than `"exhaustive"` (SPEC §6), for example from the macOS sensor without Endpoint Security; they are authentic but the capture may be partial, and `best_effort_events` counts them. The human-readable output then shows `capture: PARTIAL` for the sensor and a note. Findings are sorted by line.

Messages are sanitized: control and bidirectional-override characters from the export are escaped, so a malicious export cannot inject terminal sequences.

## WebAssembly

```bash
rustup target add wasm32-unknown-unknown
cargo build -p undenia-verify-wasm --target wasm32-unknown-unknown --profile release-wasm
# with wasm-pack, for a ready-to-import JS package:
wasm-pack build verifier/wasm --target web --release
```

```js
import init, { verify, verifyBytes, version } from "./undenia_verify_wasm.js";
await init();
const report = JSON.parse(verify(exportText, keysJsonText /* or undefined */));
// report.status: "intact" | "incomplete" | "tampered" | "error"
```

Check the WebAssembly build against the test vectors (requires `wasm-bindgen-cli` matching the `wasm-bindgen` version in `Cargo.lock`, and Node.js):

```bash
wasm-bindgen --target nodejs --out-dir pkg target/wasm32-unknown-unknown/release-wasm/undenia_verify_wasm.wasm
node verifier/wasm/tests/node-vectors.cjs pkg spec/vectors
```

`verify` returns the same JSON report as `undenia-verify --json`; on an input error it returns `{"format": "undenia-verify-report/1", "status": "error", "error": "..."}`. Use `verifyBytes(Uint8Array, keys)` to avoid any text decoding by the browser. Exports over 256 MiB are refused in the browser. Everything runs locally: nothing is uploaded.

## Notes

The verifier must stay small, dependency-light and fully reproducible: it is what auditors run. It depends on `serde`, `serde_json`, `sha2`, `ed25519-dalek`, `base64`, `ryu-js` and `thiserror` (plus `clap` for the CLI and `wasm-bindgen` for the browser).

Not yet covered: verification of `anchors.jsonl` timestamp tokens (the Merkle inclusion proofs are implemented in `undenia-format::merkle`).
