---
title: First run in five minutes
description: Record and verify your first agent session.
---

1. [Install Undenia](/en/getting-started/installation/).
2. Start your usual agent, for example Claude Code. Known agents (Claude Code, Codex, Cursor, Copilot, Aider, OpenHands) are detected automatically.
3. Open the Undenia tray icon: the agent appears and its actions are listed live.
4. Verify your log:

   ```bash
   undenia verify
   ```

   Expected result: `intact`.

## What you are seeing

Each line in the live view is an event observed by the sensor: a process started, a file written, a network connection, a request to a model. None of them comes from the agent itself. See [how it works](/en/concepts/how-it-works/).

## If the result is not `intact`

The verifier tells you whether the log was **tampered with** (a fingerprint or a signature does not match) or is **incomplete** (events at the end are not signed yet, or the sensor declared lost events). See [verify a log](/en/guides/verify-a-log/).
