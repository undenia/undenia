// SPDX-License-Identifier: Apache-2.0
import { Client, TransportError, type Transport } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import { agentsSdkVersion, UndeniaTracingProcessor } from "../src/index.js";
import { replay } from "./fixtures.js";
import { MemoryTransport, memoryFactory } from "./helpers.js";

const span = (data: any, traceId: string, spanId: string, parentId: string | null = null, error: any = null) => ({
  spanData: data,
  traceId,
  spanId,
  parentId,
  startedAt: null,
  endedAt: null,
  error,
});

describe("UndeniaTracingProcessor", () => {
  it("names agents and carries handoffs and guardrails", async () => {
    const transport = new MemoryTransport();
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport), sdkVersion: "9.9.9" });
    await replay(proc, "responses_tool");
    expect(await proc.flush()).toBe(true);
    const events = transport.events;
    // One client per agent: order holds per agent.
    const triage = events.filter((e) => e.agent.id === "Triage");
    const specialist = events.filter((e) => e.agent.id === "Weather specialist");
    expect(triage.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
    expect(specialist.map((e) => e.kind)).toEqual(["llm.request", "llm.response", "mcp.call", "mcp.result", "llm.request", "llm.response"]);
    expect(triage[0].data.guardrails).toEqual(["polite"]);
    expect(specialist[0].data).toMatchObject({ handoff_from: "Triage", handoff_to: "Weather specialist" });
    expect(specialist[2].data).not.toHaveProperty("handoff_from");
    expect(events[0].data.via).toEqual({ name: "openai-agents", version: "9.9.9" });
    const stats = proc.stats;
    expect(stats).toMatchObject({ spansRecorded: 4, spansIgnored: 6, clients: 2, errors: 0, sent: 8 });
    await proc.close();
    expect(proc.stats.clients).toBe(0);
  });

  it("reads the Agents SDK version by default", async () => {
    expect(agentsSdkVersion()).toMatch(/^\d+\.\d+\.\d+/);
    const transport = new MemoryTransport();
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport) });
    await replay(proc, "responses_failed");
    await proc.flush();
    expect(transport.events[0].data.via.version).toBe(agentsSdkVersion());
    await proc.shutdown();
  });

  it("falls back to the workflow, then the default", async () => {
    const transport = new MemoryTransport();
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport), agentFrom: ["workflow"] });
    await replay(proc, "chat_stream");
    await proc.forceFlush();
    expect(new Set(transport.events.map((e) => e.agent.id))).toEqual(new Set(["weather-desk"]));
    const other = new MemoryTransport();
    const fallback = new UndeniaTracingProcessor({ clientFactory: memoryFactory(other), agentFrom: [], defaultAgentId: "fallback" });
    await fallback.onSpanEnd(span({ type: "function", name: "f", input: "{}", output: "ok" }, "t", "s") as any);
    await fallback.flush();
    expect(other.events.map((e) => e.agent.id)).toEqual(["fallback", "fallback"]);
  });

  it("declares a guardrail tripwire as a denied approval", async () => {
    const transport = new MemoryTransport();
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport) });
    const trace = { traceId: "t1", name: "desk" } as any;
    const agent = span({ type: "agent", name: "Triage" }, "t1", "a");
    const guard = span({ type: "guardrail", name: "no_pii", triggered: true }, "t1", "g", "a");
    const gen = span({ type: "generation", input: [], model: "m" }, "t1", "m", "a", { message: "Error getting response" });
    await proc.onTraceStart(trace);
    for (const s of [agent, guard, gen]) await proc.onSpanStart(s as any);
    await proc.onSpanEnd(guard as any);
    await proc.onSpanEnd(gen as any);
    await proc.onSpanEnd(agent as any);
    await proc.onTraceEnd(trace);
    await proc.flush();
    const events = transport.events;
    expect(events.map((e) => e.kind)).toEqual(["approval.decided", "llm.request", "llm.response"]);
    expect(events[0].agent.id).toBe("Triage");
    expect(events[0].data).toMatchObject({ decision: "denied", approver: "guardrail:no_pii" });
    expect(events[1].data.guardrail_triggered).toEqual(["no_pii"]);
    expect(proc.stats.guardrailsDenied).toBe(1);
  });

  it("can leave guardrail tripwires out, and skips unnamed ones", async () => {
    const transport = new MemoryTransport();
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport), guardrailApprovals: false });
    await proc.onTraceStart({ traceId: "t", name: "" } as any);
    await proc.onSpanEnd(span({ type: "guardrail", name: "g", triggered: true }, "t", "g") as any);
    await proc.onSpanEnd(span({ type: "guardrail", name: "" }, "t", "g2") as any);
    await proc.onSpanEnd(span({ type: "handoff" }, "t", "h") as any);
    for (let i = 0; i < 40; i++) await proc.onSpanEnd(span({ type: "guardrail", name: `g${i}`, triggered: true }, "t", "x") as any);
    await proc.onSpanEnd(span({ type: "guardrail", name: "lost" }, "unknown-trace", "y") as any);
    await proc.flush();
    expect(transport.events).toEqual([]);
    expect(proc.stats.spansIgnored).toBe(0);
  });

  it("never lets an internal failure reach the agent", async () => {
    const messages: string[] = [];
    const proc = new UndeniaTracingProcessor({
      clientFactory: () => {
        throw new TypeError("cannot build");
      },
      onError: (m) => {
        messages.push(m);
        throw new Error("broken callback");
      },
    });
    await expect(replay(proc, "responses_tool")).resolves.toBeDefined();
    expect(proc.stats.errors).toBe(4);
    expect(messages).toEqual(Array(4).fill("@undenia/openai-agents: TypeError"));
    const odd = {
      get traceId(): string {
        throw new Error("x");
      },
    };
    await proc.onTraceStart(odd as any);
    await proc.onTraceEnd(odd as any);
    await proc.onSpanStart(null as any);
    expect(proc.stats.errors).toBe(7);
  });

  it("does not slow the agent when Undenia is down, and chains the drops", async () => {
    let down = true;
    const kept = new MemoryTransport();
    const transport: Transport = {
      send: (batch) => (down ? Promise.reject(new TransportError("down", false)) : kept.send(batch)),
    };
    const proc = new UndeniaTracingProcessor({
      clientFactory: (agentId, agentName) => new Client({ agentId, agentName, transport, flushIntervalMs: 5, maxRetries: 0 }),
    });
    const started = Date.now();
    await replay(proc, "responses_tool");
    expect(Date.now() - started).toBeLessThan(200);
    await proc.flush(2000);
    const stats = proc.stats;
    expect(stats.droppedAfterRetries + stats.rejected).toBe(8);
    down = false;
    await replay(proc, "responses_failed");
    await proc.flush(2000);
    expect(kept.events.length).toBe(2);
    expect(kept.events.every((e) => e.data.connector_dropped === 8)).toBe(true);
    await proc.close();
  });

  it("retires the least recently used client", async () => {
    const transport = new MemoryTransport();
    const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport), maxClients: 1 });
    await replay(proc, "responses_tool");
    await proc.close();
    expect(proc.stats).toMatchObject({ clients: 0, sent: 8 });
  });

  it("checks its options and builds real clients", async () => {
    expect(() => new UndeniaTracingProcessor({ agentFrom: ["team" as any] })).toThrow(/unknown agent sources/);
    expect(() => new UndeniaTracingProcessor({ defaultAgentId: "" })).toThrow(/defaultAgentId/);
    expect(() => new UndeniaTracingProcessor({ maxClients: 0 })).toThrow(/maxClients/);
    const proc = new UndeniaTracingProcessor({
      endpoint: "unix:///nonexistent/undenia.sock",
      token: "unused",
      onError: () => undefined,
      clientOptions: { maxRetries: 0, flushIntervalMs: 5 },
    });
    await proc.onSpanEnd(span({ type: "function", name: "f", input: "{}", output: "ok" }, "t", "s") as any);
    await proc.flush(1000);
    expect(proc.stats.droppedAfterRetries).toBe(2);
    await proc.close(500);
  });
});
