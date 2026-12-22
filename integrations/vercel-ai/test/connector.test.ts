// SPDX-License-Identifier: Apache-2.0
// The recorder: middleware and tool wrapper behaviour, and failure isolation
// (a failure of Undenia never breaks or slows the application).
import { Client } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import { Undenia } from "../src/core.js";
import { contentHash } from "../src/mapping.js";
import { drain, MemoryTransport, memoryFactory, memoryRecorder, sleep, streamOf } from "./helpers.js";

const model = { specificationVersion: "v4", provider: "test.chat", modelId: "m" };
const params = { prompt: [{ role: "user", content: [{ type: "text", text: "PROMPT-MARK" }] }] };
const result = {
  content: [{ type: "text", text: "ANSWER-MARK" }],
  finishReason: "stop",
  usage: { inputTokens: 2, outputTokens: 1 },
  response: { id: "r", modelId: "m-1" },
};
const parts = [
  { type: "text-start", id: "0" },
  { type: "text-delta", id: "0", delta: "ANSWER-" },
  { type: "text-delta", id: "0", delta: "MARK" },
  { type: "text-end", id: "0" },
  { type: "finish", finishReason: "stop", usage: { inputTokens: 2, outputTokens: 1 } },
];

function wrapOptions(o: { generate?: () => Promise<unknown>; stream?: () => Promise<unknown>; params?: unknown } = {}) {
  return {
    doGenerate: o.generate ?? (() => Promise.resolve(structuredClone(result))),
    doStream: o.stream ?? (() => Promise.resolve({ stream: streamOf(structuredClone(parts)), request: { body: "x" } })),
    params: o.params ?? params,
    model,
  };
}

/** A client whose emit always throws. */
class ThrowingClient extends Client {
  override emit(): boolean {
    throw new Error("emit failed");
  }
}

describe("options", () => {
  it("rejects invalid settings", () => {
    const f = memoryFactory(new MemoryTransport());
    expect(() => new Undenia({ clientFactory: f, defaultAgentId: " " })).toThrow(RangeError);
    expect(() => new Undenia({ clientFactory: f, maxClients: 0 })).toThrow(RangeError);
    expect(() => new Undenia({ clientFactory: f, maxClients: 1.5 })).toThrow(RangeError);
    expect(() => new Undenia({ clientFactory: f, maxStreamBytes: -1 })).toThrow(RangeError);
    expect(() => new Undenia({ clientFactory: "x" as never })).toThrow(TypeError);
  });

  it("the middleware declares the current specification version", () => {
    const { undenia } = memoryRecorder();
    expect(undenia.middleware().specificationVersion).toBe("v4");
  });
});

describe("middleware", () => {
  it("generate: returns the model's result unchanged", async () => {
    const { undenia, transport } = memoryRecorder();
    const out = await undenia.middleware().wrapGenerate(wrapOptions());
    expect(out).toEqual(result);
    await undenia.flush();
    expect(transport.events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
    expect(transport.events[1]!.data.body_sha256).toBe(contentHash([{ type: "text", text: "ANSWER-MARK" }]));
    expect(undenia.stats).toMatchObject({ modelCalls: 1, toolCalls: 0, errors: 0, clients: 1, sent: 2 });
  });

  it("stream: passes every part through and hashes the joined answer", async () => {
    const { undenia, transport } = memoryRecorder();
    const out = await undenia.middleware().wrapStream(wrapOptions());
    expect(out.request).toEqual({ body: "x" });
    expect(await drain(out.stream)).toEqual(parts);
    await undenia.flush();
    const res = transport.events[1]!;
    expect(res.data).toMatchObject({ stream: true, tokens_in: 2, tokens_out: 1, finish_reason: "stop" });
    expect(res.data.body_sha256).toBe(contentHash([{ type: "text", text: "ANSWER-MARK" }]));
  });

  it("stream: an error part is recorded, the stream still ends normally", async () => {
    const { undenia, transport } = memoryRecorder();
    const errParts = [{ type: "error", error: Object.assign(new Error("PROMPT-MARK"), { name: "AI_APICallError" }) }];
    const out = await undenia.middleware().wrapStream(wrapOptions({ stream: () => Promise.resolve({ stream: streamOf(errParts) }) }));
    expect(await drain(out.stream)).toHaveLength(1);
    await undenia.flush();
    expect(transport.events[1]!.data.error).toBe("AI_APICallError");
  });

  it("stream: a stream that fails while read fails the reader with the same error", async () => {
    const { undenia, transport } = memoryRecorder();
    const boom = new TypeError("network");
    const out = await undenia.middleware().wrapStream(wrapOptions({ stream: () => Promise.resolve({ stream: streamOf(parts.slice(0, 2), boom) }) }));
    await expect(drain(out.stream)).rejects.toBe(boom);
    await undenia.flush();
    expect(transport.events[1]!.data).toMatchObject({ error: "TypeError" });
  });

  it("stream: a cancelled stream is declared as aborted and the cancel reaches the model", async () => {
    const { undenia, transport } = memoryRecorder();
    let cancelled: unknown;
    const source = new ReadableStream({
      pull(c) {
        c.enqueue({ type: "text-delta", id: "0", delta: "x" });
      },
      cancel(reason) {
        cancelled = reason;
      },
    });
    const out = await undenia.middleware().wrapStream(wrapOptions({ stream: () => Promise.resolve({ stream: source }) }));
    const reader = out.stream.getReader();
    await reader.read();
    await reader.cancel("user left");
    expect(cancelled).toBe("user left");
    await undenia.flush();
    expect(transport.events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
    expect(transport.events[1]!.data.aborted).toBe(true);
  });

  it("stream: a result without a ReadableStream is returned as is", async () => {
    const { undenia, transport } = memoryRecorder();
    const odd = { stream: "not a stream" };
    expect(await undenia.middleware().wrapStream(wrapOptions({ stream: () => Promise.resolve(odd) }))).toBe(odd);
    await undenia.flush();
    expect(transport.events).toHaveLength(2);
  });

  it("errors of the model reach the caller unchanged", async () => {
    const { undenia, transport } = memoryRecorder();
    const boom = Object.assign(new Error("PROMPT-MARK"), { name: "AI_APICallError", statusCode: 503 });
    const mw = undenia.middleware();
    await expect(mw.wrapGenerate(wrapOptions({ generate: () => Promise.reject(boom) }))).rejects.toBe(boom);
    await expect(mw.wrapStream(wrapOptions({ stream: () => Promise.reject(boom) }))).rejects.toBe(boom);
    await undenia.flush();
    expect(transport.events.filter((e) => e.kind === "llm.response").map((e) => e.data.status_code)).toEqual([503, 503]);
    expect(transport.text).not.toContain("PROMPT-MARK");
  });

  it("agent: providerOptions.undenia.agentId, then the middleware option, then the default", async () => {
    const { undenia, transport } = memoryRecorder({ defaultAgentId: "fallback" });
    await undenia.middleware().wrapGenerate(wrapOptions());
    await undenia.middleware({ agentId: "support-bot", agentName: "Support bot" }).wrapGenerate(wrapOptions());
    await undenia.middleware({ agentId: "support-bot" }).wrapGenerate(wrapOptions({ params: { ...params, providerOptions: { undenia: { agentId: "billing" } } } }));
    await undenia.flush();
    expect(transport.events.map((e) => e.agent)).toEqual([
      { id: "fallback", name: "fallback" },
      { id: "fallback", name: "fallback" },
      { id: "support-bot", name: "Support bot" },
      { id: "support-bot", name: "Support bot" },
      { id: "billing", name: "billing" },
      { id: "billing", name: "billing" },
    ]);
  });
});

describe("tools", () => {
  it("wraps execute, keeps the other members, leaves tools without execute alone", async () => {
    const { undenia, transport } = memoryRecorder();
    const providerTool = { type: "provider", id: "openai.web_search", args: {} };
    const plain = { description: "d", inputSchema: { x: 1 }, execute: (input: { q: string }, _options?: { toolCallId: string }) => `out:${input.q}` };
    const tools = undenia.tools({ plain, providerTool, notATool: null }, { server: "billing-mcp", agentId: "tools-bot" });
    expect(tools.providerTool).toBe(providerTool);
    expect(tools.notATool).toBeNull();
    expect(tools.plain.description).toBe("d");
    expect(tools.plain.inputSchema).toEqual({ x: 1 });
    expect(undenia.tools(tools).plain).toBe(tools.plain); // not wrapped twice
    expect(tools.plain.execute({ q: "a" }, { toolCallId: "c1" })).toBe("out:a"); // sync stays sync
    await undenia.flush();
    expect(transport.events.map((e) => [e.kind, e.agent.id, e.data.server, e.data.tool, e.data.call_id])).toEqual([
      ["mcp.call", "tools-bot", "billing-mcp", "plain", "c1"],
      ["mcp.result", "tools-bot", "billing-mcp", "plain", "c1"],
    ]);
  });

  it("async, failing, rejecting and streaming tools", async () => {
    const { undenia, transport } = memoryRecorder();
    const tools = undenia.tools({
      later: { execute: async (x: number) => x + 1 },
      throws: {
        execute: () => {
          throw new RangeError("BOOM-MARK");
        },
      },
      rejects: { execute: () => Promise.reject(new TypeError("BOOM-MARK")) },
      streams: {
        async *execute() {
          yield "partial";
          yield "final";
        },
      },
      streamFails: {
        async *execute() {
          yield "partial";
          throw new Error("BOOM-MARK");
        },
      },
    });
    expect(await tools.later.execute(1)).toBe(2);
    expect(() => tools.throws.execute()).toThrow(RangeError);
    await expect(tools.rejects.execute()).rejects.toBeInstanceOf(TypeError);
    const seen: unknown[] = [];
    for await (const v of tools.streams.execute() as AsyncIterable<unknown>) seen.push(v);
    expect(seen).toEqual(["partial", "final"]);
    const it2 = tools.streamFails.execute() as AsyncIterable<unknown>;
    await expect(
      (async () => {
        for await (const _ of it2) {
          // drain
        }
      })(),
    ).rejects.toThrow("BOOM-MARK");
    const early = tools.streams.execute() as AsyncIterable<unknown>;
    for await (const _ of early) break;
    await undenia.flush();
    const results = transport.events.filter((e) => e.kind === "mcp.result");
    expect(results.map((e) => [e.data.tool, e.data.error ?? null, e.data.preliminary_results ?? null, e.data.aborted ?? null])).toEqual([
      ["later", null, null, null],
      ["throws", "RangeError", null, null],
      ["rejects", "TypeError", null, null],
      ["streams", null, 1, null],
      ["streamFails", "Error", 1, null],
      ["streams", null, 1, true],
    ]);
    expect(results[3]!.data.result_sha256).toBe(contentHash("final"));
    // A tool call without toolCallId gets a generated id.
    expect(transport.events.find((e) => e.kind === "mcp.call")!.data.call_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(transport.text).not.toContain("BOOM-MARK");
    expect(undenia.stats.toolCalls).toBe(6);
  });
});

describe("failure isolation", () => {
  it("a transport that fails, a client factory that throws, an emit that throws, an onError that throws: the application never sees it", async () => {
    const failing = new MemoryTransport();
    failing.fail = new Error("gateway down");
    const cases: Undenia[] = [
      new Undenia({ clientFactory: memoryFactory(failing) }),
      new Undenia({
        clientFactory: () => {
          throw new Error("bad endpoint");
        },
        onError: () => {
          throw new Error("broken callback");
        },
      }),
      new Undenia({ clientFactory: (id) => new ThrowingClient({ agentId: id, transport: new MemoryTransport() }) }),
    ];
    for (const undenia of cases) {
      const mw = undenia.middleware();
      expect(await mw.wrapGenerate(wrapOptions())).toEqual(result);
      const s = await mw.wrapStream(wrapOptions());
      expect(await drain(s.stream)).toEqual(parts);
      const tools = undenia.tools({ t: { execute: (x: number) => x * 2 } });
      expect(tools.t.execute(21)).toBe(42);
      await undenia.flush(200);
      await undenia.close(200);
    }
    expect(cases[0]!.stats.droppedAfterRetries).toBeGreaterThan(0);
    expect(cases[1]!.stats.errors).toBeGreaterThanOrEqual(3);
    expect(cases[1]!.stats.lastError).toBe("@undenia/ai-sdk: Error");
    expect(cases[2]!.stats.errors).toBeGreaterThanOrEqual(3);
  });

  it("a slow gateway does not slow the model call", async () => {
    const slow = new MemoryTransport();
    slow.delayMs = 2000;
    const undenia = new Undenia({ clientFactory: memoryFactory(slow) });
    const started = performance.now();
    for (let i = 0; i < 20; i++) await undenia.middleware().wrapGenerate(wrapOptions());
    expect(performance.now() - started).toBeLessThan(1000);
    await undenia.close(10);
  });

  it("odd inputs from the AI SDK are tolerated", async () => {
    const { undenia, transport, errors } = memoryRecorder();
    const mw = undenia.middleware();
    const cyclic: Record<string, unknown> = {};
    cyclic.self = cyclic;
    expect(await mw.wrapGenerate({ ...wrapOptions(), params: cyclic, model: null })).toEqual(result);
    expect(await mw.wrapGenerate({ ...wrapOptions({ generate: () => Promise.resolve(null) }) })).toBeNull();
    await undenia.flush();
    expect(errors).toEqual([]);
    expect(transport.events.find((e) => e.kind === "llm.request")!.data.provider).toBe("unknown");
  });

  it("a failure while observing a stream part is counted, the part still flows", async () => {
    const { undenia, errors } = memoryRecorder();
    const evil = {
      get type(): string {
        throw new Error("getter");
      },
    };
    const out = await undenia.middleware().wrapStream(wrapOptions({ stream: () => Promise.resolve({ stream: streamOf([evil]) }) }));
    expect(await drain(out.stream)).toEqual([evil]);
    expect(errors).toEqual(["@undenia/ai-sdk: Error"]);
  });

  it("a failure while wrapping the stream returns the original result", async () => {
    const { undenia, errors } = memoryRecorder();
    const r = {
      get stream(): ReadableStream {
        const s = streamOf([]);
        s.getReader(); // locked: observe() cannot read it
        return s;
      },
    };
    expect(await undenia.middleware().wrapStream(wrapOptions({ stream: () => Promise.resolve(r) }))).toBe(r);
    expect(errors.length).toBeGreaterThan(0);
  });

  it("a full queue is counted and chained as connector_dropped in later events", async () => {
    const slow = new MemoryTransport();
    slow.delayMs = 50;
    const undenia = new Undenia({ clientFactory: memoryFactory(slow, { queueSize: 2 }) });
    for (let i = 0; i < 5; i++) await undenia.middleware().wrapGenerate(wrapOptions());
    expect(undenia.stats.droppedQueueFull).toBeGreaterThan(0);
    await sleep(120);
    await undenia.middleware().wrapGenerate(wrapOptions());
    await undenia.flush();
    expect(slow.events.some((e) => typeof e.data.connector_dropped === "number" && e.data.connector_dropped > 0)).toBe(true);
  });

  it("keeps at most maxClients clients, closing the oldest; close() keeps their counters", async () => {
    const transport = new MemoryTransport();
    const undenia = new Undenia({ clientFactory: memoryFactory(transport), maxClients: 2 });
    for (const agentId of ["a", "b", "a", "c", "d"]) await undenia.middleware({ agentId }).wrapGenerate(wrapOptions());
    expect(undenia.stats.clients).toBe(2);
    expect(await undenia.close()).toBe(true);
    expect(undenia.stats).toMatchObject({ clients: 0, sent: 10 });
    expect(transport.events).toHaveLength(10);
    // usable again after close
    await undenia.middleware().wrapGenerate(wrapOptions());
    expect(await undenia.flush()).toBe(true);
  });

  it("flush and close report a failure instead of throwing", async () => {
    const undenia = new Undenia({
      clientFactory: (id) => {
        const c = new Client({ agentId: id, transport: new MemoryTransport() });
        c.flush = () => Promise.reject(new Error("x"));
        c.close = () => Promise.reject(new Error("x"));
        return c;
      },
    });
    await undenia.middleware().wrapGenerate(wrapOptions());
    expect(await undenia.flush()).toBe(false);
    expect(await undenia.close()).toBe(false);
    expect(undenia.stats.errors).toBe(2);
  });
});
