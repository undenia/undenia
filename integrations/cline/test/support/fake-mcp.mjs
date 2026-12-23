#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// Minimal MCP server over stdio (JSON-RPC 2.0, one message per line) with one
// tool, `lookup`, for the Cline integration tests and end-to-end check. No dependency.
import readline from "node:readline";

const send = (msg) => process.stdout.write(JSON.stringify(msg) + "\n");
const rl = readline.createInterface({ input: process.stdin });
rl.on("line", (line) => {
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return;
  }
  if (msg.id === undefined) return; // notification
  switch (msg.method) {
    case "initialize":
      send({
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          protocolVersion: msg.params?.protocolVersion ?? "2025-06-18",
          capabilities: { tools: {} },
          serverInfo: { name: "fakemcp", version: "1.0.0" },
        },
      });
      break;
    case "tools/list":
      send({
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          tools: [
            {
              name: "lookup",
              description: "Look something up",
              inputSchema: { type: "object", properties: { query: { type: "string" } }, required: ["query"] },
            },
          ],
        },
      });
      break;
    case "tools/call":
      send({ jsonrpc: "2.0", id: msg.id, result: { content: [{ type: "text", text: "MCP-RESULT-MARK-6641" }] } });
      break;
    default:
      send({ jsonrpc: "2.0", id: msg.id, result: {} });
  }
});
