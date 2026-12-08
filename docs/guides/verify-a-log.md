---
title: Verify a log
description: Verify an evidence bundle offline, without an account.
---

Anyone can verify an Undenia export, without an account and without trusting us. You need the export (a `.jsonl` file) and, ideally, the public keys of the sensors that recorded it.

## Install

```bash
git clone https://github.com/undenia/undenia && cd undenia
cargo install --path verifier/cli
```

## Verify

```bash
undenia-verify export.jsonl --keys keys.json
```

`keys.json` lists the public keys registered for each sensor and the positions each key may sign (the server's **Export → keys.json** writes it):

```json
{"v": 2, "sensors": {"0193a1b2-c3d4-7fff-bfff-ffffffffffff": [
  {"key": "u55ueJpU-vwB6QEPiDTkQqKMjnxaey-gH546PJ4f9OA", "from_seq": 0, "until_seq": null}
]}}
```

After a key rotation, the old key gets an `until_seq`: a checkpoint it signs later is reported as tampered (`retired_key`), even if the export leaves out the rotation. An older keys file without periods (`{"sensors": {"<uuid>": ["<key>"]}}`) still works, but the report then says `pinned_legacy`, because it cannot catch a retired key.

With `--receipts receipts.jsonl --platform-key <key>`, the verifier also checks the platform's signed receipts: an export cut before what the platform stored is reported as tampered, even if it ends exactly at a checkpoint.

Without `--keys` the verifier checks the signatures against the keys written in the export itself. That proves the export is consistent, not who signed it, so the result says the keys were not pinned.

## Read the result

| Result | Exit code | Meaning |
| --- | --- | --- |
| `INTACT` | 0 | Every event is present, linked to the previous one and signed. |
| `INCOMPLETE` | 1 | Nothing was forged, but some evidence is missing: events after the last signature, or events the sensor itself declared lost (signed `sensor.gap`). |
| `TAMPERED` | 2 | The export was changed: an event was modified, inserted, reordered or deleted (including a signed range removed between two segments, `unexplained_deletion`), a signature is invalid or from an unknown or retired key, the sensor signed two different histories, or the export is shorter than a platform receipt. |
| error | 3 | The file could not be read, the keys file is invalid, or the export is empty. |

When the export was tampered with, the verifier prints the first problem with its line number, then every finding:

```text
TAMPERED: the export was modified
First problem: the event at seq 4 (line 5) does not link to seq 3: one of them was modified, or an event was replaced
```

Use `--json` for a machine-readable report. The rules are defined in the [specification](https://github.com/undenia/undenia/blob/main/spec/SPEC.md), and the [test vectors](https://github.com/undenia/undenia/tree/main/spec/vectors) show one example of each case.

## In the browser

The same verifier is compiled to WebAssembly for the verification page at verify.undenia.com: the file is checked in your browser and never uploaded.

## Limits

An export proves what it contains. If someone cuts an export exactly at a signature boundary (dropping the beginning or the end), the verifier still reports the remaining range as intact and shows which `seq` range it covers; public anchoring is what proves that later events existed.
