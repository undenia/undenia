---
title: SDKs
description: Declare what your agent does and verify evidence logs from Python or TypeScript.
sidebar:
  order: 2
---

The Python and TypeScript SDKs serve two purposes.

## Declare what the agent does

The sensor sees processes, files and network connections. The SDKs let the agent's own code add what only it knows: which model it called, which MCP tool it used, which human approved an action. These *declared* events are sent to the local sensor (Unix socket or named pipe) or to the gateway (HTTPS), which chain and sign them. They are always compared with what the sensor observed, never trusted on their own.

Prompts, request and response bodies, tool arguments and results never leave the process: only their SHA-256 is sent, as the evidence format requires.

```python
from undenia import Client, trace_tool

client = Client(agent_id="support-bot")

@trace_tool(client, server="filesystem")
def read_file(path: str) -> str:
    ...
```

```ts
import { createClient, traceTool } from "@undenia/sdk/node";

const client = createClient({ agentId: "support-bot" });
const readFile = traceTool(client, { server: "filesystem" }, (args: { path: string }) => fs.readFileSync(args.path, "utf8"));
```

## Verify an export without our verifier

Both SDKs contain a complete verifier, written independently of the Rust one, that gives the same answer on the same export: `intact` (exit code 0), `incomplete` (1), `tampered` (2), or input error (3). Auditors can cross-check one implementation with another.

```bash
pip install undenia
undenia-verify-py export.jsonl --keys keys.json

npx @undenia/sdk export.jsonl --keys keys.json   # undenia-verify-js
```

The TypeScript verifier also runs in the browser: the export is checked locally and never uploaded.

See the [Python SDK](https://github.com/undenia/undenia/tree/main/sdks/python) and [TypeScript SDK](https://github.com/undenia/undenia/tree/main/sdks/typescript) READMEs for the full API.
