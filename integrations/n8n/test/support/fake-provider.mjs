// SPDX-License-Identifier: Apache-2.0
/**
 * Fake OpenAI-compatible provider for the n8n connector's integration tests,
 * the capture script and the end-to-end script. No network, no key: it
 * listens on loopback and follows a script chosen by a marker in the first
 * user message (`SCENARIO:<name>`).
 *
 * It answers both APIs that n8n's OpenAI Chat Model node uses: Chat
 * Completions (`/chat/completions`, node option "Use Responses API" off) and
 * the Responses API (`/responses`, the default from node version 1.3), each
 * plain or streamed (server-sent events).
 *
 * Each scenario is a list of steps; the step is the number of tool calls
 * already answered in the conversation. A step is a list of tool calls, or a
 * text answer when the scenario has no step left.
 *
 * Usage as a module: `const p = await startFakeProvider(); p.url; await p.close();`
 * Usage as a program: `node fake-provider.mjs <port>` (prints the URL).
 */
import http from "node:http";

/** A model name the provider always answers with HTTP 500. */
export const FAIL_MODEL = "fail-model";
export const ANSWER_TEXT = "ANSWER-MARK-5521 the payroll of carol is 4200";

/** Scenario name -> steps; each step is a list of [tool, args]. */
export const SCENARIOS = {
  lookup: [[["lookup", { query: "ARG-MARK-1104 carol's payroll" }]]],
  broken: [[["broken", { query: "ARG-MARK-2207 dave's address" }]]],
  mcp: [[["search_notes", { query: "MCP-ARG-MARK-3301 eve's diagnosis" }]]],
  "mcp-error": [[["delete_notes", { query: "MCP-ARG-MARK-3302 eve's notes" }]]],
  both: [[["lookup", { query: "ARG-MARK-1104 carol's payroll" }]], [["search_notes", { query: "MCP-ARG-MARK-3301 eve's diagnosis" }]]],
};

function textOf(content) {
  if (typeof content === "string") return content;
  return JSON.stringify(content ?? "");
}

function scenarioOf(items) {
  for (const m of items) {
    if (m.role !== "user") continue;
    const match = /SCENARIO:([a-z-]+)/.exec(textOf(m.content));
    if (match) return match[1];
  }
  return null;
}

/** Tool names offered: Chat Completions nests them under `function`, the Responses API does not. */
function toolNames(body) {
  return new Set((body.tools ?? []).map((t) => t.function?.name ?? t.name));
}

/** Tool calls already answered: assistant `tool_calls` (Chat Completions) or `function_call` items (Responses). */
function stepOf(items) {
  let step = 0;
  for (const m of items) {
    if (m.role === "assistant" && Array.isArray(m.tool_calls) && m.tool_calls.length) step++;
    if (m.type === "function_call") step++;
  }
  return step;
}

function plan(items, body, options) {
  const tools = toolNames(body);
  const steps = SCENARIOS[scenarioOf(items)] ?? [];
  const step = stepOf(items);
  // A step with several parallel calls counts once per call in the Responses API.
  const index = Math.min(step, steps.length);
  // n8n prefixes MCP tools with the MCP Client node's name (`notes_search_notes`).
  const offered = (name) => [...tools].find((t) => t === name || t.endsWith(`_${name}`));
  const calls = tools.size && index < steps.length ? steps[index].flatMap(([name, args]) => (offered(name) ? [[offered(name), args]] : [])) : [];
  return { calls, answer: options.answer ?? ANSWER_TEXT };
}

const USAGE_CHAT = { prompt_tokens: 11, completion_tokens: 3, total_tokens: 14 };
const USAGE_RESPONSES = { input_tokens: 11, output_tokens: 3, total_tokens: 14, input_tokens_details: { cached_tokens: 0 }, output_tokens_details: { reasoning_tokens: 0 } };

function chatCompletions(res, body, n, options) {
  const messages = Array.isArray(body.messages) ? body.messages : [];
  const { calls, answer } = plan(messages, body, options);
  const message = calls.length
    ? {
        role: "assistant",
        content: null,
        tool_calls: calls.map(([name, args], i) => ({ index: i, id: `call_${n}_${i}`, type: "function", function: { name, arguments: JSON.stringify(args) } })),
      }
    : { role: "assistant", content: answer };
  const finish = calls.length ? "tool_calls" : "stop";
  const base = { id: `chatcmpl-${n}`, created: 1798000000, model: body.model ?? "fake-model" };
  if (body.stream) {
    res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
    const chunk = (delta, finishReason, extra = {}) =>
      res.write(`data: ${JSON.stringify({ ...base, object: "chat.completion.chunk", choices: [{ index: 0, delta, finish_reason: finishReason }], ...extra })}\n\n`);
    chunk({ role: "assistant", ...(calls.length ? { tool_calls: message.tool_calls } : { content: message.content }) }, null);
    chunk({}, finish, { usage: USAGE_CHAT });
    res.end("data: [DONE]\n\n");
    return;
  }
  res.writeHead(200, { "content-type": "application/json" });
  res.end(JSON.stringify({ ...base, object: "chat.completion", choices: [{ index: 0, message, finish_reason: finish }], usage: USAGE_CHAT }));
}

function responsesApi(res, body, n, options) {
  const input = typeof body.input === "string" ? [{ role: "user", content: body.input }] : Array.isArray(body.input) ? body.input : [];
  const { calls, answer } = plan(input, body, options);
  const output = calls.length
    ? calls.map(([name, args], i) => ({ type: "function_call", id: `fc_${n}_${i}`, call_id: `call_${n}_${i}`, name, arguments: JSON.stringify(args), status: "completed" }))
    : [{ type: "message", id: `msg_${n}`, role: "assistant", status: "completed", content: [{ type: "output_text", text: answer, annotations: [] }] }];
  const response = {
    id: `resp_${n}`,
    object: "response",
    created_at: 1798000000,
    status: "completed",
    model: body.model ?? "fake-model",
    output,
    usage: USAGE_RESPONSES,
    parallel_tool_calls: true,
    tool_choice: "auto",
    tools: body.tools ?? [],
  };
  if (body.stream) {
    res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
    let seq = 0;
    const event = (type, data) => res.write(`event: ${type}\ndata: ${JSON.stringify({ type, sequence_number: seq++, ...data })}\n\n`);
    event("response.created", { response: { ...response, status: "in_progress", output: [], usage: null } });
    output.forEach((item, i) => {
      if (item.type === "message") {
        event("response.output_item.added", { output_index: i, item: { ...item, status: "in_progress", content: [] } });
        event("response.content_part.added", { output_index: i, item_id: item.id, content_index: 0, part: { type: "output_text", text: "", annotations: [] } });
        event("response.output_text.delta", { output_index: i, item_id: item.id, content_index: 0, delta: answer });
        event("response.output_text.done", { output_index: i, item_id: item.id, content_index: 0, text: answer });
        event("response.content_part.done", { output_index: i, item_id: item.id, content_index: 0, part: item.content[0] });
      } else {
        event("response.output_item.added", { output_index: i, item: { ...item, arguments: "", status: "in_progress" } });
        event("response.function_call_arguments.delta", { output_index: i, item_id: item.id, delta: item.arguments });
        event("response.function_call_arguments.done", { output_index: i, item_id: item.id, arguments: item.arguments });
      }
      event("response.output_item.done", { output_index: i, item });
    });
    event("response.completed", { response });
    res.end();
    return;
  }
  res.writeHead(200, { "content-type": "application/json" });
  res.end(JSON.stringify(response));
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
      requests.push({ method: req.method, url: req.url, headers: req.headers, body });
      const path = (req.url ?? "").split("?")[0];
      if (req.method === "GET" && path.endsWith("/models")) {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ object: "list", data: [{ id: "gpt-4.1-mini", object: "model", owned_by: "fake" }] }));
        return;
      }
      if (body.model === FAIL_MODEL) {
        res.writeHead(500, { "content-type": "application/json" });
        res.end(JSON.stringify({ error: { message: "upstream failure", type: "server_error" } }));
        return;
      }
      const n = requests.length;
      if (path.endsWith("/chat/completions")) chatCompletions(res, body, n, options);
      else if (path.endsWith("/responses")) responsesApi(res, body, n, options);
      else {
        res.writeHead(404, { "content-type": "application/json" });
        res.end(JSON.stringify({ error: { message: "not found", type: "invalid_request_error" } }));
      }
    });
  });
  await new Promise((resolve) => server.listen(options.port ?? 0, "127.0.0.1", resolve));
  const { port } = server.address();
  return {
    port,
    url: `http://127.0.0.1:${port}/v1`,
    requests,
    close: () =>
      new Promise((resolve) => {
        server.closeAllConnections?.();
        server.close(() => resolve());
      }),
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const p = await startFakeProvider({ port: Number(process.argv[2] ?? 0) });
  console.log(p.url);
}
