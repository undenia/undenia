// SPDX-License-Identifier: Apache-2.0
// A minimal MCP server over stdio (newline-delimited JSON-RPC), for the tests
// and the end-to-end script. Its result carries a marker that must never leak.
import { createInterface } from "node:readline";

const send = (msg) => process.stdout.write(JSON.stringify(msg) + "\n");
const tool = {
  name: "search_notes",
  description: "Search the notes.",
  inputSchema: { type: "object", properties: { query: { type: "string" } }, required: ["query"] },
};

createInterface({ input: process.stdin }).on("line", (line) => {
  if (!line.trim()) return;
  const msg = JSON.parse(line);
  if (msg.id === undefined) return; // notification
  const reply = (result) => send({ jsonrpc: "2.0", id: msg.id, result });
  switch (msg.method) {
    case "initialize":
      reply({
        protocolVersion: msg.params?.protocolVersion ?? "2025-06-18",
        capabilities: { tools: {} },
        serverInfo: { name: "notes", version: "1.0.0" },
      });
      break;
    case "tools/list":
      reply({ tools: [tool] });
      break;
    case "tools/call":
      reply({ content: [{ type: "text", text: `MCP-RESULT-MARK-6620 for ${msg.params?.arguments?.query}` }] });
      break;
    case "ping":
      reply({});
      break;
    default:
      send({ jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: "method not found" } });
  }
});
