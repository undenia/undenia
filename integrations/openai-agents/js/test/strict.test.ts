// SPDX-License-Identifier: Apache-2.0
/** Strict mode: pure mapping, the model wrapper and the processor's gate, without a real run. */
import type { Model, ModelRequest, ModelResponse, StreamEvent } from "@openai/agents";
import { contentSha256, sanitizeData, TransportError } from "@undenia/sdk";
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import {
  isStrictModel,
  llmRequestBefore,
  REFUSAL_MESSAGE,
  requestedToolCalls,
  responseOnly,
  strictModel,
  toolCallBefore,
  UndeniaStrictModeError,
  UndeniaTracingProcessor,
  buildEvents,
} from "../src/index.js";
import { Pending, type StrictGate } from "../src/strict.js";
import { GatedTransport, memoryFactory } from "./helpers.js";

const EMPTY = contentSha256(new Uint8Array(0));

class OpenAIResponsesModel {
  _model = "gpt-r";
  _client = { baseURL: "https://api.openai.com/v1" };
}
class OpenAIChatCompletionsModel {
  #model = "hidden";
  get hidden(): string {
    return this.#model;
  }
}

function request(over: Partial<ModelRequest> = {}): ModelRequest {
  return {
    systemInstructions: "be brief",
    input: "hello",
    modelSettings: {},
    tools: [],
    outputType: "text",
    handoffs: [],
    tracing: false,
    ...over,
  };
}

const fnCall = (name: string, args: string, callId = "call_1") => ({ type: "function_call", name, arguments: args, callId });
const response = (output: unknown[]): ModelResponse => ({ output, usage: {} }) as unknown as ModelResponse;

describe("strict mapping", () => {
  it("llm.request before the call", () => {
    const e = llmRequestBefore("tok", new OpenAIResponsesModel(), "sys", [{ role: "user", content: "x" }], {
      traceId: "trace_1",
      parentId: "span_1",
      workflow: "wf",
      sdkVersion: "1.2.3",
      startedAt: "2026-01-02T03:04:05.123Z",
    });
    expect(e.kind).toBe("llm.request");
    expect(e.data).toEqual({
      trace_id: "trace_1",
      parent_span_id: "span_1",
      workflow: "wf",
      started_at: "2026-01-02T03:04:05.123000000Z",
      via: { name: "openai-agents", version: "1.2.3" },
      declared_before_call: true,
      api: "responses",
      api_host: "api.openai.com",
      provider: "openai",
      model: "gpt-r",
      request_id: "tok",
      body_sha256: contentSha256({ instructions: "sys", input: [{ role: "user", content: "x" }] }),
      tokens_in: 0,
      tokens_out: 0,
    });
  });

  it("llm.request: private model members, plain objects", () => {
    const chat = llmRequestBefore("t", new OpenAIChatCompletionsModel(), undefined, "in", { modelName: "gpt-c" });
    expect(chat.data).toMatchObject({ api: "chat_completions", provider: "unknown", model: "gpt-c" });
    expect(chat.data.started_at).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{9}Z$/);
    expect(chat.data.body_sha256).toBe(contentSha256({ instructions: null, input: "in" }));
    const plain = llmRequestBefore("t", { model: "llama/x" }, "s", "i");
    expect(plain.data).toMatchObject({ provider: "llama", model: "llama/x" });
    expect(plain.data).not.toHaveProperty("api");
    expect(llmRequestBefore("t", null, null, null).data).toMatchObject({ model: "unknown", provider: "unknown" });
  });

  it("mcp.call before the call", () => {
    const e = toolCallBefore("tok", "lookup", undefined, '{"q":1}', { traceId: "t" });
    expect(e).toEqual({
      kind: "mcp.call",
      data: expect.objectContaining({
        server: "openai-agents:local",
        tool: "lookup",
        call_id: "tok",
        args_sha256: contentSha256('{"q":1}'),
        declared_before_call: true,
        trace_id: "t",
      }) as unknown,
    });
    expect(toolCallBefore("t", "", "notes", undefined).data).toMatchObject({ server: "notes", tool: "unknown", args_sha256: EMPTY });
  });

  it("requested tool calls: local tools only, handoffs and hosted tools left out", () => {
    const output = [
      { type: "message", content: [] },
      fnCall("lookup", '{"q":1}'),
      fnCall("transfer_to_b", "{}", "call_2"),
      { type: "function_call", name: "obj", arguments: { a: 1 }, call_id: "call_3" },
      { type: "computer_call", action: { type: "click" }, callId: "call_4" },
      { type: "shell_call", action: { commands: ["ls"] } },
      { type: "apply_patch_call", operation: { type: "create_file" } },
      { type: "hosted_tool_call", name: "web_search" },
      { type: "function_call" },
    ];
    const calls = requestedToolCalls(output, [{ type: "shell", name: "my_shell" }, { type: "function", name: "lookup" }], [{ toolName: "transfer_to_b" }]);
    expect(calls).toEqual([
      { tool: "lookup", args: '{"q":1}', callId: "call_1" },
      { tool: "obj", args: '{"a":1}', callId: "call_3" },
      { tool: "computer", args: '{"type":"click"}', callId: "call_4" },
      { tool: "my_shell", args: '{"commands":["ls"]}', callId: undefined },
      { tool: "apply_patch", args: '{"type":"create_file"}', callId: undefined },
      { tool: "unknown", args: undefined, callId: undefined },
    ]);
  });

  it("response only: linked to the declared request", () => {
    const llm = buildEvents({ type: "response", _input: "x", _response: { id: "r" } }, { traceId: "t", spanId: "s" });
    const [r] = responseOnly(llm, "tok");
    expect(r!.kind).toBe("llm.response");
    expect(r!.data).toMatchObject({ request_id: "tok", request_body_sha256: contentSha256("x"), declared_before_call: true });
    const withheld = buildEvents({ type: "response" }, { traceId: "t", spanId: "s" });
    expect(responseOnly(withheld, "tok")[0]!.data).not.toHaveProperty("request_body_sha256");
    const tool = buildEvents({ type: "function", name: "t", input: "a", output: "b" }, { traceId: "t", spanId: "s" });
    const [result] = responseOnly(tool, "tok");
    expect(result!.data).toMatchObject({ call_id: "tok", declared_before_call: true });
  });

  it("property: no content leaks from strict declarations", () => {
    const skeleton = JSON.stringify([
      sanitizeData(llmRequestBefore("t", { model: "m" }, "", "").data),
      sanitizeData(toolCallBefore("t", "x", undefined, "").data),
    ]);
    const text = fc.string({ minLength: 12, maxLength: 120 });
    fc.assert(
      fc.property(text, text, text, (instructions, prompt, args) => {
        const needles = [instructions, prompt, args].map((v) => JSON.stringify(v).slice(1, -1));
        fc.pre(needles.every((n) => !skeleton.includes(n)));
        const w = JSON.stringify([
          sanitizeData(llmRequestBefore("t", { model: "m" }, instructions, [{ role: "user", content: prompt }]).data),
          sanitizeData(toolCallBefore("t", "x", undefined, args).data),
        ]);
        return needles.every((n) => !w.includes(n));
      }),
      { numRuns: 100 },
    );
  });
});

describe("Pending", () => {
  it("finds a token by any of its keys, once", () => {
    const p = new Pending();
    p.push(["a", "b"], "t1");
    p.push(["b"], "t2");
    expect(p.length).toBe(2);
    expect(p.pop(["x", "b"])).toBe("t1");
    expect(p.pop(["a"])).toBeUndefined();
    expect(p.pop(["b"])).toBe("t2");
    expect(p.pop(["b"])).toBeUndefined();
    expect(p.length).toBe(0);
  });

  it("discards and stays bounded", () => {
    const p = new Pending(2);
    p.push(["k"], "t1");
    p.push(["k"], "t2");
    p.push(["k"], "t3");
    expect(p.length).toBe(2);
    expect(p.pop(["k"])).toBe("t2");
    p.discard("t3");
    p.discard("missing");
    expect(p.pop(["k"])).toBeUndefined();
    p.push(["k", "j"], "t4");
    p.push(["k"], "t4");
    expect(p.length).toBe(1);
    expect(p.pop(["k"])).toBe("t4");
  });
});

class FakeModel implements Model {
  calls: string[] = [];
  secret = 7;
  constructor(private readonly output: unknown[]) {}
  getResponse(): Promise<ModelResponse> {
    this.calls.push("get");
    return Promise.resolve(response(this.output));
  }
  async *getStreamedResponse(): AsyncIterable<StreamEvent> {
    this.calls.push("stream");
    await Promise.resolve();
    yield { type: "output_text_delta", delta: "x" };
    yield { type: "response_done", response: { id: "r", usage: {}, output: this.output } } as unknown as StreamEvent;
  }
  peek(): number {
    return this.secret;
  }
}

function gate(strict: boolean, refuse: "none" | "request" | "tools" = "none") {
  const log: string[] = [];
  const g: StrictGate = {
    strict,
    gateRequest: (_m, _r, name) => {
      log.push(`request ${name ?? ""}`);
      return refuse === "request" ? Promise.reject(new UndeniaStrictModeError()) : Promise.resolve();
    },
    gateTools: (_r, output) => {
      log.push(`tools ${output.length}`);
      return refuse === "tools" ? Promise.reject(new UndeniaStrictModeError()) : Promise.resolve();
    },
  };
  return { g, log };
}

async function drain(events: AsyncIterable<StreamEvent>): Promise<string[]> {
  const out: string[] = [];
  for await (const e of events) out.push(e.type);
  return out;
}

describe("strictModel", () => {
  it("passes calls on when not strict", async () => {
    const inner = new FakeModel([fnCall("t", "{}")]);
    const { g, log } = gate(false);
    const m = strictModel(g, inner);
    await m.getResponse(request());
    expect(await drain(m.getStreamedResponse(request()))).toEqual(["output_text_delta", "response_done"]);
    expect(log).toEqual([]);
    expect(inner.calls).toEqual(["get", "stream"]);
  });

  it("declares the request then the tool calls", async () => {
    const inner = new FakeModel([fnCall("t", "{}")]);
    const { g, log } = gate(true);
    const m = strictModel(g, inner, "named");
    await m.getResponse(request());
    expect(await drain(m.getStreamedResponse(request()))).toEqual(["output_text_delta", "response_done"]);
    expect(log).toEqual(["request named", "tools 1", "request named", "tools 1"]);
  });

  it("a refused request is never sent", async () => {
    const inner = new FakeModel([]);
    const m = strictModel(gate(true, "request").g, inner);
    await expect(m.getResponse(request())).rejects.toThrow(REFUSAL_MESSAGE);
    await expect(drain(m.getStreamedResponse(request()))).rejects.toBeInstanceOf(UndeniaStrictModeError);
    expect(inner.calls).toEqual([]);
  });

  it("refused tool calls never reach the runner", async () => {
    const m = strictModel(gate(true, "tools").g, new FakeModel([fnCall("t", "{}")]));
    await expect(m.getResponse(request())).rejects.toBeInstanceOf(UndeniaStrictModeError);
    const seen: string[] = [];
    await expect(
      (async () => {
        for await (const e of m.getStreamedResponse(request())) seen.push(e.type);
      })(),
    ).rejects.toBeInstanceOf(UndeniaStrictModeError);
    expect(seen).toEqual(["output_text_delta"]);
  });

  it("is transparent otherwise", async () => {
    const inner = new FakeModel([]);
    const { g } = gate(true);
    const m = strictModel(g, inner);
    expect(isStrictModel(m)).toBe(true);
    expect(isStrictModel(inner)).toBe(false);
    expect(isStrictModel(null)).toBe(false);
    expect(strictModel(g, m)).toBe(m);
    expect(m.constructor.name).toBe("FakeModel");
    expect(m instanceof FakeModel).toBe(true);
    expect((m as FakeModel).peek()).toBe(7);
    expect((m as FakeModel).secret).toBe(7);
    const advice = m.getRetryAdvice!({ request: request(), error: new UndeniaStrictModeError(), stream: false, attempt: 1 });
    expect(advice).toMatchObject({ suggested: false });
    expect(m.getRetryAdvice!({ request: request(), error: new Error("x"), stream: false, attempt: 1 })).toBeUndefined();
    const advised = strictModel(g, Object.assign(new FakeModel([]), { getRetryAdvice: () => ({ suggested: true }) }));
    expect(advised.getRetryAdvice!({ request: request(), error: new Error("x"), stream: false, attempt: 1 })).toEqual({ suggested: true });
  });
});

describe("processor gate", () => {
  it("reads strict mode from the environment", () => {
    expect(new UndeniaTracingProcessor({ env: {} }).strict).toBe(false);
    expect(new UndeniaTracingProcessor({ env: { UNDENIA_OPENAI_AGENTS_STRICT: " TRUE " } }).strict).toBe(true);
    expect(new UndeniaTracingProcessor({ env: { UNDENIA_OPENAI_AGENTS_STRICT: "true" }, strict: false }).strict).toBe(false);
    expect(() => new UndeniaTracingProcessor({ env: { UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT: "soon" } })).toThrow(RangeError);
    expect(() => new UndeniaTracingProcessor({ env: { UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT: "61" } })).toThrow(RangeError);
    expect(() => new UndeniaTracingProcessor({ strictTimeoutMs: 0 })).toThrow(RangeError);
    expect(new UndeniaTracingProcessor({ env: { UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT: "0.5" } })).toBeInstanceOf(UndeniaTracingProcessor);
    expect(new UndeniaTracingProcessor({ env: { UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT: " " } })).toBeInstanceOf(UndeniaTracingProcessor);
  });

  it("outside a trace: declared under the default agent, refused on failure, timeout bounded", async () => {
    const transport = new GatedTransport((e) => e.kind === "mcp.call");
    const errors: string[] = [];
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport), strict: true, onError: (m) => errors.push(m) });
    await proc.gateRequest(new FakeModel([]), request());
    await proc.gateTools(request(), []);
    await expect(proc.gateTools(request(), [fnCall("t", "{}"), fnCall("u", "{}", "call_9")])).rejects.toBeInstanceOf(UndeniaStrictModeError);
    expect(transport.events.map((e) => [e.kind, e.agent.id])).toEqual([["llm.request", "openai-agents"]]);
    expect(proc.stats).toMatchObject({ strictDeclared: 1, strictRefused: 2 });
    expect(errors.at(-1)).toContain(REFUSAL_MESSAGE);
    await proc.close();
  });

  it("a broken client factory fails closed, and so does a slow Undenia", async () => {
    const broken = new UndeniaTracingProcessor({
      strict: true,
      clientFactory: () => {
        throw new Error("no client");
      },
    });
    await expect(broken.gateRequest(new FakeModel([]), request())).rejects.toBeInstanceOf(UndeniaStrictModeError);
    expect(broken.stats.errors).toBeGreaterThan(0);
    const slow = new UndeniaTracingProcessor({
      strict: true,
      strictTimeoutMs: 30,
      clientFactory: memoryFactory({ send: () => new Promise((_, reject) => setTimeout(() => reject(new TransportError("late", true)), 500)) }),
    });
    const started = Date.now();
    await expect(slow.gateRequest(new FakeModel([]), request())).rejects.toBeInstanceOf(UndeniaStrictModeError);
    expect(Date.now() - started).toBeLessThan(400);
  });

  it("links a function span through the model's call id", async () => {
    const transport = new GatedTransport(() => false);
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport), strict: true });
    await proc.gateTools(request(), [fnCall("t", "{}", "call_x")]);
    const declared = await (async () => {
      await proc.flush();
      return transport.events[0];
    })();
    proc.onFunctionToolCallId({ spanId: "span_f" }, "call_x");
    proc.onFunctionToolCallId({ spanId: "span_g" }, "call_unknown");
    await proc.onSpanEnd({
      spanData: { type: "function", name: "renamed", input: "", output: "" },
      traceId: "trace_other",
      spanId: "span_f",
      parentId: null,
      startedAt: null,
      endedAt: null,
      error: null,
    } as never);
    await proc.flush();
    const result = transport.events.find((e) => e.kind === "mcp.result");
    expect(result.data.call_id).toBe(declared.data.call_id);
    expect(transport.events.filter((e) => e.kind === "mcp.call")).toHaveLength(1);
    expect(proc.stats.strictUnmatched).toBe(0);
  });

  it("learns MCP server labels from listing and call spans", async () => {
    const transport = new GatedTransport(() => false);
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport), strict: true, onError: () => {
      throw new Error("broken callback");
    } });
    const end = (spanData: unknown, spanId: string) =>
      proc.onSpanEnd({ spanData, traceId: "trace_1", spanId, parentId: null, startedAt: null, endedAt: null, error: null } as never);
    await end({ type: "mcp_tools", server: "notes", result: ["search_notes", 3] }, "s1");
    await end({ type: "function", name: "other", input: "", output: "", mcp_data: '{"server":"files"}' }, "s2");
    await end({ type: "function", name: "third", input: "", output: "", mcp_data: "plain" }, "s3");
    await end({ type: "function", name: "fourth", input: "", output: "", mcp_data: { server: "obj" } }, "s4");
    await proc.gateTools(request(), [fnCall("search_notes", "{}"), fnCall("other", "{}"), fnCall("third", "{}"), fnCall("fourth", "{}"), fnCall("lookup", "{}")]);
    await proc.flush();
    const servers = transport.events.filter((e) => e.data.declared_before_call).map((e) => e.data.server);
    expect(servers).toEqual(["notes", "files", "plain", "obj", "openai-agents:local"]);
    // Spans that ended with no declaration are counted, and the callback's failure ignored.
    expect(proc.stats.strictUnmatched).toBe(3);
  });
});
