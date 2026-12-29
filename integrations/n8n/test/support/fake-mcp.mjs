// SPDX-License-Identifier: Apache-2.0
/**
 * Minimal MCP server over Streamable HTTP (plain JSON answers, no SSE), for
 * the integration tests and the end-to-end script: n8n's MCP Client Tool
 * reaches it through `undenia-gateway` (`/mcp/notes`). Its results carry
 * markers that must never leak into the evidence.
 *
 * Usage as a module: `const m = await startFakeMcp(); m.url; await m.close();`
 */
import http from "node:http";

export const MCP_RESULT = "MCP-RESULT-MARK-6620 eve's diagnosis is confidential";
export const MCP_ERROR = "MCP-ERROR-MARK-6621 cannot delete eve's notes";

const TOOLS = [
  {
    name: "search_notes",
    description: "Search the notes.",
    inputSchema: { type: "object", properties: { query: { type: "string" } }, required: ["query"] },
  },
  {
    name: "delete_notes",
    description: "Delete notes.",
    inputSchema: { type: "object", properties: { query: { type: "string" } }, required: ["query"] },
  },
];

export async function startFakeMcp(options = {}) {
  const calls = [];
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      if (req.method === "GET") {
        res.writeHead(405).end();
        return;
      }
      if (req.method === "DELETE") {
        res.writeHead(200).end();
        return;
      }
      let msg;
      try {
        msg = JSON.parse(raw || "{}");
      } catch {
        res.writeHead(400).end();
        return;
      }
      if (msg.id === undefined) {
        res.writeHead(202).end();
        return;
      }
      const headers = { "content-type": "application/json" };
      let result;
      switch (msg.method) {
        case "initialize":
          result = {
            protocolVersion: msg.params?.protocolVersion ?? "2025-06-18",
            capabilities: { tools: {} },
            serverInfo: { name: "notes", version: "1.0.0" },
          };
          headers["mcp-session-id"] = "fake-session";
          break;
        case "tools/list":
          result = { tools: TOOLS };
          break;
        case "tools/call":
          calls.push(msg.params);
          result =
            msg.params?.name === "delete_notes"
              ? { content: [{ type: "text", text: MCP_ERROR }], isError: true }
              : { content: [{ type: "text", text: MCP_RESULT }], isError: false };
          break;
        case "ping":
          result = {};
          break;
        default:
          res.writeHead(200, headers);
          res.end(JSON.stringify({ jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: "method not found" } }));
          return;
      }
      res.writeHead(200, headers);
      res.end(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result }));
    });
  });
  await new Promise((resolve) => server.listen(options.port ?? 0, "127.0.0.1", resolve));
  const { port } = server.address();
  return {
    port,
    url: `http://127.0.0.1:${port}/mcp`,
    calls,
    close: () =>
      new Promise((resolve) => {
        server.closeAllConnections?.();
        server.close(() => resolve());
      }),
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const m = await startFakeMcp({ port: Number(process.argv[2] ?? 0) });
  console.log(m.url);
}
