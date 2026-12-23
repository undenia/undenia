// SPDX-License-Identifier: Apache-2.0
/**
 * Fake OpenAI-compatible provider for the Cline integration tests and the
 * end-to-end check. No network, no key: it listens on loopback and follows a
 * plan chosen by the model name.
 *
 * - Cline CLI 3.x sends native tools: the provider answers with streamed tool
 *   calls (`tool_calls`), one per turn, then the terminal `submit_and_exit`.
 * - Cline CLI 2.x and Cline for VS Code (legacy core) send no tools: the
 *   provider answers with the XML tool blocks the legacy core parses.
 * - Model `fake-fail` gets HTTP 500 (a failed model call).
 *
 * The step is the number of tool results (native) or assistant turns
 * (legacy) already in the conversation.
 */
import http from "node:http";

export const ANSWER_TEXT = "ANSWER-MARK-5521";
export const SHELL_OUT = "SHELL-OUT-MARK-4410";
export const SHELL_CMD = `echo ${SHELL_OUT}; true ARG-MARK-7391`;
export const FAIL_CMD = "exit 3 # FAIL-ARG-MARK-1188";
export const FILE_NAME = "FILE-MARK-6627.txt";
export const FILE_CONTENT = "FILE-CONTENT-MARK-3054";
export const MISSING_FILE = "MISSING-MARK-2290.txt";
export const MCP_ARG = "MCP-ARG-MARK-8150";
export const MCP_RESULT = "MCP-RESULT-MARK-6641"; // answered by fake-mcp.mjs
export const STRICT_FILE = "STRICT-MARK-7702.txt";

/** Native plans (Cline CLI 3.x): model -> list of [tool, args(workdir)]. */
const NATIVE = {
  "fake-tools": (w) => [
    ["run_commands", { commands: [SHELL_CMD] }],
    ["run_commands", { commands: [FAIL_CMD] }],
    ["editor", { path: `${w}/${FILE_NAME}`, new_text: FILE_CONTENT }],
    ["read_files", { files: [{ path: `${w}/${MISSING_FILE}` }] }],
    ["records__lookup", { query: MCP_ARG }],
  ],
  "fake-one": () => [["run_commands", { commands: [SHELL_CMD] }]],
  "fake-local": (w) => [
    ["run_commands", { commands: [SHELL_CMD] }],
    ["editor", { path: `${w}/${FILE_NAME}`, new_text: FILE_CONTENT }],
  ],
  "fake-strict": (w) => [["editor", { path: `${w}/${STRICT_FILE}`, new_text: FILE_CONTENT }]],
};

const xml = (tool, params) =>
  `<${tool}>\n${Object.entries(params)
    .map(([k, v]) => `<${k}>${v}</${k}>`)
    .join("\n")}\n</${tool}>`;

/** Legacy plans (Cline CLI 2.x, Cline for VS Code): model -> list of XML tool blocks. */
const LEGACY = {
  "fake-tools": () => [
    xml("execute_command", { command: SHELL_CMD, requires_approval: "false" }),
    xml("execute_command", { command: FAIL_CMD, requires_approval: "false" }),
    xml("write_to_file", { path: FILE_NAME, content: FILE_CONTENT }),
    xml("read_file", { path: MISSING_FILE }),
    xml("use_mcp_tool", { server_name: "records", tool_name: "lookup", arguments: JSON.stringify({ query: MCP_ARG }) }),
  ],
  "fake-one": () => [xml("execute_command", { command: SHELL_CMD, requires_approval: "false" })],
  "fake-local": () => [
    xml("execute_command", { command: SHELL_CMD, requires_approval: "false" }),
    xml("write_to_file", { path: FILE_NAME, content: FILE_CONTENT }),
  ],
  "fake-strict": () => [xml("write_to_file", { path: STRICT_FILE, content: FILE_CONTENT })],
};

function sse(res, chunks) {
  const body = chunks.map((c) => `data: ${JSON.stringify(c)}\n\n`).join("") + "data: [DONE]\n\n";
  res.writeHead(200, { "content-type": "text/event-stream", "content-length": Buffer.byteLength(body) });
  res.end(body);
}

function json(res, status, body) {
  const raw = JSON.stringify(body);
  res.writeHead(status, { "content-type": "application/json", "content-length": Buffer.byteLength(raw) });
  res.end(raw);
}

/**
 * Start the provider. `key`: the bearer it requires (the gateway's upstream key).
 * `workdir()`: the project directory of the current run (absolute paths in native plans).
 */
export async function startFakeProvider({ key, workdir = () => "." } = {}) {
  const seen = [];
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      if (req.method === "GET") return json(res, 200, { object: "list", data: Object.keys(NATIVE).map((id) => ({ id, object: "model" })) });
      let body;
      try {
        body = JSON.parse(raw || "{}");
      } catch {
        return json(res, 400, { error: { message: "bad json" } });
      }
      const model = String(body.model ?? "");
      seen.push({ path: req.url, model, stream: body.stream === true, tools: (body.tools ?? []).map((t) => t.function?.name) });
      if (key && req.headers.authorization !== `Bearer ${key}`) return json(res, 401, { error: { message: "bad key" } });
      if (model === "fake-fail") return json(res, 500, { error: { message: "upstream exploded", type: "server_error" } });
      const messages = Array.isArray(body.messages) ? body.messages : [];
      const base = { id: "chatcmpl-e2e", object: "chat.completion.chunk", created: 1798000000, model };
      const usage = { ...base, choices: [], usage: { prompt_tokens: 9, completion_tokens: 3, total_tokens: 12 } };
      const native = Array.isArray(body.tools) && body.tools.length > 0;
      if (native) {
        const plan = (Object.hasOwn(NATIVE, model) ? NATIVE[model] : NATIVE["fake-one"])(workdir());
        const done = messages.filter((m) => m.role === "tool").length;
        const names = body.tools.map((t) => t.function?.name);
        let call;
        if (done < plan.length) {
          const [tool, args] = plan[done];
          call = { index: 0, id: `call_${done}`, type: "function", function: { name: tool, arguments: JSON.stringify(args) } };
        } else if (names.includes("submit_and_exit") && done === plan.length) {
          call = {
            index: 0,
            id: `call_${done}`,
            type: "function",
            function: { name: "submit_and_exit", arguments: JSON.stringify({ summary: `${ANSWER_TEXT} all steps done`, verified: true }) },
          };
        }
        const delta = call ? { tool_calls: [call] } : { content: ANSWER_TEXT };
        return sse(res, [
          { ...base, choices: [{ index: 0, delta: { role: "assistant" } }] },
          { ...base, choices: [{ index: 0, delta }] },
          { ...base, choices: [{ index: 0, delta: {}, finish_reason: call ? "tool_calls" : "stop" }] },
          usage,
        ]);
      }
      const plan = (Object.hasOwn(LEGACY, model) ? LEGACY[model] : LEGACY["fake-one"])(workdir());
      const turn = messages.filter((m) => m.role === "assistant").length;
      const text = turn < plan.length ? plan[turn] : xml("attempt_completion", { result: ANSWER_TEXT });
      return sse(res, [
        { ...base, choices: [{ index: 0, delta: { role: "assistant", content: text } }] },
        { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
        usage,
      ]);
    });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const { port } = server.address();
  return {
    port,
    url: `http://127.0.0.1:${port}`,
    seen,
    close: () => new Promise((r) => server.close(() => r())),
  };
}
