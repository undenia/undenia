---
title: How it works
description: Sensor, gateway, ingestion, anchoring and verification at a glance.
---

```mermaid
flowchart LR
  A[Agent] -->|model calls| G[Gateway]
  S[Sensor] -. observes .-> A
  G -->|signed events| I[Ingestion]
  S -->|signed events| I
  I --> L[(Append-only log)]
  L --> N[Public anchoring]
  L --> V[Verifier]
```

1. The **sensor** observes what the agent does: processes, files, network.
2. The **gateway** records exchanges between the agent and the model.
3. Both send signed events to **ingestion**, which chains them and writes them to storage that nobody can modify.
4. Fingerprints are **anchored** on public ledgers to prove the date and integrity of the log.
