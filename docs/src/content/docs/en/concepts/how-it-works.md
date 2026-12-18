---
title: How it works
description: Sensor, gateway, ingestion, anchoring and verification.
---

Undenia captures what an agent does from places the agent cannot control, then makes the record tamper-evident.

```text
            model calls
  Agent ───────────────► Gateway ──┐
    ▲                              │ signed events
    │ observes                     ▼
  Sensor ───── signed events ──► Ingestion ──► Append-only log ──► Public anchoring
                                                     │
                                                     └──► Verifier
```

1. The **sensor** observes what the agent does through the operating system: processes, files, network connections, access to secrets. It uses eBPF on Linux, ETW on Windows and user-space sampling on macOS (partial capture, marked as such), and attributes each event to the agent through the process tree.
2. The **gateway** sits between the agent and its model providers and MCP tools. It records prompts, responses, tool calls, tokens and costs. The agent only holds a gateway key, never the real provider keys.
3. Both send signed events to **ingestion**, which checks the signatures, chains the events and writes them to storage that nobody can modify.
4. Fingerprints of the log are **anchored** on public ledgers, such as Bitcoin through OpenTimestamps, and with timestamping authorities, to prove when the log existed in its exact form.
5. The **verifier** checks the whole chain offline, without trusting Undenia or the operator of the platform.

## What is never trusted

What the agent says about itself (its transcript, its own logs) is useful context, but it is never the source of truth. When both are available, Undenia shows the agent's account next to what was observed, so that declared but unexecuted actions, and executed but undeclared ones, stand out.
