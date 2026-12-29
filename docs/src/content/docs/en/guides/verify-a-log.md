---
title: Verify a log
description: Check an evidence bundle yourself, offline, without trusting anyone.
sidebar:
  order: 1
---

Anyone can verify an evidence bundle, without an account and without trusting Undenia:

```bash
undenia-verify evidence.jsonl
```

## Try it without installing anything

The repository contains test logs. Check an intact one, delete a line, then check again:

```bash
curl -LO https://raw.githubusercontent.com/undenia/undenia/main/spec/vectors/valid-chain.jsonl
undenia-verify valid-chain.jsonl      # INTACT
sed '3d' valid-chain.jsonl > edited.jsonl
undenia-verify edited.jsonl           # TAMPERED, with the missing event
```

## Reading the result

| Result | Meaning |
| --- | --- |
| `intact` | Every event is chained and signed. Nothing was modified, deleted or reordered. |
| `incomplete` | Nothing was modified, but the last events are not signed yet, or the sensor declared lost events. The report lists them. |
| `tampered` | A fingerprint or a signature does not match. The report gives the exact sequence number of the first line that was modified, deleted or moved. |

The verifier exits with a non-zero code whenever the result is not `intact`, so you can use it in scripts and pipelines.

## What the verifier needs

- the exported log (JSON Lines);
- the public keys of the sensors, which are included in their signed checkpoints and key rotation events;
- optionally `anchors.jsonl`, to check the dates against public ledgers.

The verifier is open source. You can read it, build it yourself and compare the result. See the [evidence format](/en/reference/evidence-format/) for the exact rules.
