// SPDX-License-Identifier: Apache-2.0
/**
 * A small OpenAI-compatible provider for tests (Responses and Chat
 * Completions, JSON and SSE), same behaviour as `../tests/fake_openai.py`:
 * call a handoff tool once, then the first function tool once, then answer.
 */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";

export const ANSWER_TEXT = "ANSWER-MARK-5521 the forecast is sunny";
export const TOOL_ARG_VALUE = "ARG-MARK-9034 street of bob";
export const FAIL_MODEL = "fail-model";

type Bag = Record<string, any>;

function toolNames(request: Bag): string[] {
  return ((request.tools ?? []) as Bag[]).map((t) => t.name ?? t.function?.name).filter((n): n is string => typeof n === "string");
}

function decide(request: Bag, outputs: string[]): [string, string] | null {
  const names = toolNames(request);
  const handoffs = names.filter((n) => n.startsWith("transfer_to_"));
  if (handoffs.length && !outputs.length) return [handoffs[0]!, "{}"];
  const functions = names.filter((n) => !n.startsWith("transfer_to_"));
  if (functions.length && !outputs.includes("function")) return [functions[0]!, JSON.stringify({ query: TOOL_ARG_VALUE })];
  return null;
}

const usage = {
  input_tokens: 11,
  output_tokens: 3,
  total_tokens: 14,
  input_tokens_details: { cached_tokens: 0, cache_write_tokens: 0 },
  output_tokens_details: { reasoning_tokens: 0 },
};

export class FakeOpenAI {
  private server: Server | undefined;
  private n = 0;
  readonly seenModels: string[] = [];

  constructor(private readonly expectedKey?: string) {}

  async start(port = 0): Promise<string> {
    this.server = createServer((req, res) => {
      void this.handle(req, res);
    });
    await new Promise<void>((resolve) => this.server!.listen(port, "127.0.0.1", resolve));
    return `http://127.0.0.1:${(this.server.address() as AddressInfo).port}/v1`;
  }

  async stop(): Promise<void> {
    await new Promise<void>((resolve) => {
      this.server?.close(() => {
        resolve();
      });
      this.server?.closeAllConnections();
    });
  }

  private async handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const request = JSON.parse(Buffer.concat(chunks).toString() || "{}") as Bag;
    const model = String(request.model ?? "m");
    this.seenModels.push(model);
    if (this.expectedKey && req.headers.authorization !== `Bearer ${this.expectedKey}`) {
      this.json(res, 401, { error: { message: "bad key", type: "auth" } });
      return;
    }
    if (model === FAIL_MODEL) {
      this.json(res, 400, { error: { message: "bad request", type: "invalid_request" } });
      return;
    }
    const n = ++this.n;
    if (req.url?.endsWith("/responses")) this.responses(res, request, model, n);
    else if (req.url?.endsWith("/chat/completions")) this.chat(res, request, model, n);
    else this.json(res, 404, { error: { message: "not found" } });
  }

  private responses(res: ServerResponse, request: Bag, model: string, n: number): void {
    const items = Array.isArray(request.input) ? (request.input as Bag[]) : [];
    const calls = new Map(items.filter((i) => i.type === "function_call").map((i) => [i.call_id, String(i.name)]));
    const outputs = items
      .filter((i) => i.type === "function_call_output")
      .map((i) => ((calls.get(i.call_id) ?? "").startsWith("transfer_to_") ? "handoff" : "function"));
    const decision = decide(request, outputs);
    const item: Bag = decision
      ? { type: "function_call", id: `fc_${n}`, call_id: `call_${n}`, name: decision[0], arguments: decision[1], status: "completed" }
      : {
          type: "message",
          id: `msg_${n}`,
          role: "assistant",
          status: "completed",
          content: [{ type: "output_text", text: ANSWER_TEXT, annotations: [] }],
        };
    const response = {
      id: `resp_${n}`,
      object: "response",
      created_at: 1798000000,
      model,
      status: "completed",
      output: [item],
      parallel_tool_calls: true,
      tool_choice: "auto",
      tools: [],
      usage,
    };
    if (!request.stream) {
      this.json(res, 200, response);
      return;
    }
    const started = { ...response, status: "in_progress", output: [], usage: null };
    const events: [string, Bag][] = [
      ["response.created", { response: started }],
      ["response.in_progress", { response: started }],
      ["response.output_item.added", { output_index: 0, item }],
    ];
    if (item.type === "message") {
      events.push(["response.output_text.delta", { item_id: item.id, output_index: 0, content_index: 0, delta: ANSWER_TEXT, logprobs: [] }]);
    }
    events.push(["response.output_item.done", { output_index: 0, item }], ["response.completed", { response }]);
    this.sse(
      res,
      events.map(([name, body], seq) => `event: ${name}\ndata: ${JSON.stringify({ type: name, sequence_number: seq, ...body })}\n\n`),
    );
  }

  private chat(res: ServerResponse, request: Bag, model: string, n: number): void {
    const messages = (request.messages ?? []) as Bag[];
    const names = new Map<string, string>();
    for (const m of messages) for (const c of (m.tool_calls ?? []) as Bag[]) names.set(c.id, c.function?.name ?? "");
    const outputs = messages
      .filter((m) => m.role === "tool")
      .map((m) => ((names.get(m.tool_call_id) ?? "").startsWith("transfer_to_") ? "handoff" : "function"));
    const decision = decide(request, outputs);
    const message: Bag = { role: "assistant", content: decision ? null : ANSWER_TEXT };
    if (decision) message.tool_calls = [{ id: `call_${n}`, type: "function", function: { name: decision[0], arguments: decision[1] } }];
    const finish = decision ? "tool_calls" : "stop";
    const chatUsage = { prompt_tokens: 11, completion_tokens: 3, total_tokens: 14 };
    if (!request.stream) {
      this.json(res, 200, {
        id: `chatcmpl-${n}`,
        object: "chat.completion",
        created: 1798000000,
        model,
        choices: [{ index: 0, message, finish_reason: finish }],
        usage: chatUsage,
      });
      return;
    }
    const base = { id: `chatcmpl-${n}`, object: "chat.completion.chunk", created: 1798000000, model };
    const delta: Bag = { role: "assistant" };
    if (decision) delta.tool_calls = [{ index: 0, ...(message.tool_calls as Bag[])[0] }];
    else delta.content = ANSWER_TEXT;
    const bodies = [
      { ...base, choices: [{ index: 0, delta }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: finish }] },
      { ...base, choices: [], usage: chatUsage },
    ];
    this.sse(res, [...bodies.map((b) => `data: ${JSON.stringify(b)}\n\n`), "data: [DONE]\n\n"]);
  }

  private json(res: ServerResponse, status: number, body: unknown): void {
    const raw = Buffer.from(JSON.stringify(body));
    res.writeHead(status, { "content-type": "application/json", "content-length": raw.length });
    res.end(raw);
  }

  private sse(res: ServerResponse, chunks: string[]): void {
    const raw = Buffer.from(chunks.join(""));
    res.writeHead(200, { "content-type": "text/event-stream", "content-length": raw.length });
    res.end(raw);
  }
}
