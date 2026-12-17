---
title: Evidence
description: Why an Undenia log is tamper-evident.
---

Each event contains the fingerprint (SHA-256 hash) of the previous one. Changing, deleting or moving a single event changes its fingerprint, which no longer matches the next event: the rest of the chain breaks at that exact point.

The sensor regularly **signs** the head of its chain with its own Ed25519 key, at least every 1,000 events or every 10 seconds, and always when it stops. A signature proves which sensor recorded the events and that nothing was changed since.

Fingerprints are then **anchored** on independent ledgers (Bitcoin through OpenTimestamps, timestamping authorities). Once anchored, a fingerprint proves that the log existed in that exact form at that date.

Only fingerprints are published, never your data.

## Completeness

A chain can be intact and still have holes if capture stopped. Undenia makes gaps visible:

- every sensor numbers its events without gaps;
- the sensor itself records lost events (buffer overflow, crash) as a `sensor.gap` event;
- heartbeats reveal a sensor that went silent.

## Personal data

Large or sensitive content, such as prompts or file contents, is never placed inside the chain. Only its fingerprint is chained; the content is stored separately. Personal data can therefore be erased without breaking the chain.

The exact rules are in the [evidence format](/en/reference/evidence-format/).
