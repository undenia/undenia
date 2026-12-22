// SPDX-License-Identifier: Apache-2.0
/**
 * Fake OpenAI-compatible provider (chat completions) for the tests and the
 * end-to-end script. No network, no key: it listens on loopback and follows a
 * scenario chosen by a marker in the conversation (`SCENARIO:<name>`).
 *
 * - `answer` (default): a text answer;
 * - `tool`: one call of the `lookup` tool, then a text answer;
 * - `broken`: one call of the `broken` tool, then a text answer;
 * - `invoice`: one call of `lookup_invoice` (examples/quickstart.mjs), then a text answer;
 * - `fail`: HTTP 500.
 *
 * Streamed answers are cut into several chunks so the connector has to join them.
 */
import http from "node:http";

export const ANSWER_TEXT = "ANSWER-MARK-5521 alice owes 42 euros";
export const TOOL_ARG = "TOOL-ARG-MARK-7781";

const SCENARIOS = {
  tool: [["lookup", { query: TOOL_ARG }]],
  broken: [["broken", { query: TOOL_ARG }]],
  invoice: [["lookup_invoice", { customer: TOOL_ARG }]],
};

function scenarioOf(messages) {
  for (const m of messages) {
    const text = typeof m.content === "string" ? m.content : JSON.stringify(m.content ?? "");
    const match = /SCENARIO:([a-z-]+)/.exec(text);
    if (match) return match[1];
  }
  return "answer";
}

function stepOf(messages) {
  return messages.filter((m) => m.role === "tool").length;
}

export async function startFakeProvider(options = {}) {
  const requests = [];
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
      const messages = Array.isArray(body.messages) ? body.messages : [];
      const scenario = scenarioOf(messages);
      if (scenario === "fail") {
        res.writeHead(500, { "content-type": "application/json" });
        res.end(JSON.stringify({ error: { message: "upstream failure", type: "server_error" } }));
        return;
      }
      const n = requests.length;
      const calls = stepOf(messages) === 0 ? (SCENARIOS[scenario] ?? []) : [];
      const toolCalls = calls.map(([name, args], i) => ({
        index: i,
        id: `call_${n}_${i}`,
        type: "function",
        function: { name, arguments: JSON.stringify(args) },
      }));
      const text = options.answer ?? ANSWER_TEXT;
      const finish = calls.length ? "tool_calls" : "stop";
      const usage = { prompt_tokens: 11, completion_tokens: 3, total_tokens: 14 };
      const base = { id: `chatcmpl-${n}`, created: 1798000000, model: `${body.model ?? "fake-model"}-2026` };
      if (body.stream) {
        res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
        const chunk = (delta, finish_reason, extra = {}) =>
          res.write(`data: ${JSON.stringify({ ...base, object: "chat.completion.chunk", choices: [{ index: 0, delta, finish_reason }], ...extra })}\n\n`);
        if (calls.length) {
          chunk({ role: "assistant", tool_calls: toolCalls }, null);
        } else {
          const words = text.split(" ");
          words.forEach((w, i) => chunk(i === 0 ? { role: "assistant", content: w } : { content: ` ${w}` }, null));
        }
        chunk({}, finish);
        res.write(`data: ${JSON.stringify({ ...base, object: "chat.completion.chunk", choices: [], usage })}\n\n`);
        res.end("data: [DONE]\n\n");
      } else {
        const message = calls.length ? { role: "assistant", content: null, tool_calls: toolCalls } : { role: "assistant", content: text };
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
