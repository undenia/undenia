---
title: First run in five minutes
description: Record and verify your first agent session.
---

1. [Install Undenia](/en/getting-started/installation/).
2. Start your usual agent, for example Claude Code. Known agents (Claude Code, Codex, Cursor, Gemini CLI, Aider, OpenHands) are detected automatically.
3. Let the agent work for a minute. By default the sensor writes a local file, one JSON line per event, in its export folder:

   | System | Folder |
   | --- | --- |
   | Linux | `/var/lib/undenia/export/` |
   | Windows | `C:\ProgramData\Undenia\export\` |
   | macOS | `/Library/Application Support/Undenia/export/` |

4. Verify that file with `undenia-verify`, from the release archive. Administrator rights are needed to read the folder:

   ```bash
   sudo undenia-verify /var/lib/undenia/export/<sensor>.jsonl
   ```

   Expected result: `INTACT`.

## What you are seeing

Each line of the file is an event observed by the sensor: a process started, a file written, a network connection, a request to a model. None of them comes from the agent itself. See [how it works](/en/concepts/how-it-works/).

## If the result is not `intact`

The verifier tells you whether the log was **tampered with** (a fingerprint or a signature does not match) or is **incomplete** (events at the end are not signed yet, or the sensor declared lost events). See [verify a log](/en/guides/verify-a-log/).
