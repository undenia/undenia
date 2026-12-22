// SPDX-License-Identifier: Apache-2.0
/**
 * Fake OpenAI-compatible provider for the OpenCode integration tests and the
 * end-to-end script. No network, no key: it listens on loopback and follows a
 * script chosen by a marker in the first user message (`SCENARIO:<name>`).
 *
 * Each scenario is a list of steps; the step is the number of assistant tool
 * calls already in the conversation. A step is a list of tool calls, or a text
 * answer when the scenario has no step left.
 *
 * Usage as a module: `const p = await startFakeProvider({ answer }); p.url; await p.close();`
 * Usage as a program: `node fake-provider.mjs <port>` (prints the URL).
 */
import http from "node:http";

export const ANSWER_TEXT = "ANSWER-MARK-5521";

/** Scenario name -> steps; each step is a list of [tool, args]. */
export const SCENARIOS = {
  bash: [[["bash", { command: "echo TOOL-OUT-MARK-1", description: "print a marker" }]]],
  "bash-fail": [[["bash", { command: "exit 3", description: "fail on purpose" }]]],
  read: [[["read", { filePath: "SECRET-FILE.txt" }]]],
  "read-missing": [[["read", { filePath: "no-such-file.txt" }]]],
  write: [[["write", { filePath: "out.txt", content: "WRITTEN-MARK-2 alice payroll" }]]],
  mcp: [[["fakemcp_lookup", { query: "MCP-ARG-MARK-3" }]]],
  subagent: [
    [["task", { description: "run a subagent", prompt: "SCENARIO:bash inside the subagent", subagent_type: "general" }]],
  ],
  multi: [
    [["bash", { command: "echo TOOL-OUT-MARK-1", description: "print a marker" }]],
    [["read", { filePath: "SECRET-FILE.txt" }]],
  ],
};

function scenarioOf(messages) {
  for (const m of messages) {
    if (m.role !== "user") continue;
    const text = typeof m.content === "string" ? m.content : JSON.stringify(m.content ?? "");
    const match = /SCENARIO:([a-z-]+)/.exec(text);
    if (match) return match[1];
  }
  return null;
}

function stepOf(messages) {
  return messages.filter((m) => m.role === "assistant" && Array.isArray(m.tool_calls) && m.tool_calls.length).length;
}

export async function startFakeProvider(options = {}) {
  const requests = [];
  let failNext = options.failFirst ?? 0;
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {
        /* keep {} */
      }
      requests.push({ url: req.url, headers: req.headers, body });
      if (failNext > 0) {
        failNext--;
        res.writeHead(500, { "content-type": "application/json" });
        res.end(JSON.stringify({ error: { message: "upstream failure", type: "server_error" } }));
        return;
      }
      const messages = Array.isArray(body.messages) ? body.messages : [];
      const tools = new Set((body.tools ?? []).map((t) => t.function?.name));
      const steps = SCENARIOS[scenarioOf(messages)] ?? [];
      const step = stepOf(messages);
      const calls = tools.size && step < steps.length ? steps[step].filter(([name]) => tools.has(name)) : [];
      const n = requests.length;
      const message = calls.length
        ? {
            role: "assistant",
            content: null,
            tool_calls: calls.map(([name, args], i) => ({
              index: i,
              id: `call_${n}_${i}`,
              type: "function",
              function: { name, arguments: JSON.stringify(args) },
            })),
          }
        : { role: "assistant", content: options.answer ?? ANSWER_TEXT };
      const finish = calls.length ? "tool_calls" : "stop";
      const usage = { prompt_tokens: 11, completion_tokens: 3, total_tokens: 14 };
      const base = { id: `chatcmpl-${n}`, created: 1798000000, model: body.model ?? "fake-model" };
      if (body.stream) {
        res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
        const chunk = (delta, finish_reason, extra = {}) =>
          res.write(`data: ${JSON.stringify({ ...base, object: "chat.completion.chunk", choices: [{ index: 0, delta, finish_reason }], ...extra })}\n\n`);
        chunk({ role: "assistant", ...(calls.length ? { tool_calls: message.tool_calls } : { content: message.content }) }, null);
        chunk({}, finish, { usage });
        res.end("data: [DONE]\n\n");
      } else {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ ...base, object: "chat.completion", choices: [{ index: 0, message, finish_reason: finish }], usage }));
      }
    });
  });
  await new Promise((resolve) => server.listen(options.port ?? 0, "127.0.0.1", resolve));
  const { port } = server.address();
  return {
    port,
    url: `http://127.0.0.1:${port}/v1`,
    requests,
    close: () => new Promise((resolve) => server.close(() => resolve())),
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const p = await startFakeProvider({ port: Number(process.argv[2] ?? 0) });
  console.log(p.url);
}
