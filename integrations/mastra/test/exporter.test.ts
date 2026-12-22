// SPDX-License-Identifier: Apache-2.0
import { Client, type Transport } from "@undenia/sdk";
import { describe, expect, it, vi } from "vitest";

import { LOCAL_SERVER, mastraVersion, type MastraTracingEvent, UndeniaExporter, type UndeniaExporterOptions } from "../src/index.js";
import { capture, MemoryTransport, memoryFactory, VERSIONS } from "./helpers.js";

async function replay(events: MastraTracingEvent[], options: UndeniaExporterOptions = {}) {
  const transport = new MemoryTransport();
  const exporter = new UndeniaExporter({ clientFactory: memoryFactory(transport), mastraVersion: "9.9.9", ...options });
  for (const e of events) exporter.onTracingEvent(e);
  await exporter.shutdown();
  return { exporter, transport, events: transport.events };
}

const MARKERS = ["PROMPT-MARK", "INSTRUCTIONS-MARK", "RESULT-MARK", "BOOM-MARK", "ARG-MARK", "ANSWER-MARK", "WF-INPUT-MARK", "carol", "dave", "eve"];

describe.each(VERSIONS)("recorded spans of Mastra %s", (version) => {
  const fixture = capture(version);
  const modern = version !== "1.0.0";

  it("declares one llm pair per model call and one mcp pair per tool call", async () => {
    const { events, exporter } = await replay(fixture.scenarios.generate!.events);
    const kinds = events.map((e) => e.kind);
    // Two model calls (tool call, then the answer) and one tool call.
    expect(kinds.filter((k) => k === "llm.request")).toHaveLength(2);
    expect(kinds.filter((k) => k === "llm.response")).toHaveLength(2);
    expect(kinds.filter((k) => k === "mcp.call")).toHaveLength(1);
    expect(kinds.filter((k) => k === "mcp.result")).toHaveLength(1);
    expect(exporter.stats.spansRecorded).toBe(3);
    expect(exporter.stats.errors).toBe(0);
    for (const e of events) {
      expect(e.agent).toEqual({ id: "payroll-agent", name: "Payroll Agent" });
      expect(e.data.via).toEqual({ name: "mastra", version: "9.9.9" });
      expect(e.data.source).toBeUndefined();
      expect(e.data.trace_id).toMatch(/^[0-9a-f]{32}$/);
      expect(e.data.started_at).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{9}Z$/);
    }
    const llm = events.filter((e) => e.kind === "llm.response");
    expect(llm.map((e) => e.data.model)).toEqual(["gpt-test", "gpt-test"]);
    expect(llm.map((e) => e.data.provider)).toEqual(["openai", "openai"]);
    expect(llm.map((e) => e.data.tokens_out)).toEqual([3, 3]);
    expect(llm.map((e) => e.data.finish_reason)).toEqual(["tool-calls", "stop"]);
    const tool = events.find((e) => e.kind === "mcp.result");
    expect(tool.data).toMatchObject({ server: LOCAL_SERVER, tool: "lookup" });
    expect(tool.data.error).toBeUndefined();
    if (modern) expect(tool.data.tool_call_id).toBe("call_1_0");
    const raw = JSON.stringify(events);
    for (const m of MARKERS) expect(raw).not.toContain(m);
  });

  it("records a streamed run like a generated one", async () => {
    const { events } = await replay(fixture.scenarios.stream!.events);
    const kinds = events.map((e) => e.kind as string).sort();
    expect(kinds).toEqual(["llm.request", "llm.request", "llm.response", "llm.response", "mcp.call", "mcp.result"]);
    expect(events.filter((e) => e.kind === "llm.response").every((e) => e.data.streaming === true)).toBe(true);
  });

  it("marks a failed tool call without its message", async () => {
    const { events } = await replay(fixture.scenarios["tool-error"]!.events);
    const result = events.find((e) => e.kind === "mcp.result");
    expect(result.data.tool).toBe("broken");
    expect(result.data.error).toBeTypeOf("string");
    expect(JSON.stringify(events)).not.toContain("BOOM-MARK");
    const empty = events.find((e) => e.kind === "mcp.call");
    expect(result.data.args_sha256).toBe(empty.data.args_sha256);
  });

  it("marks a failed model call", async () => {
    const { events } = await replay(fixture.scenarios["model-error"]!.events);
    const responses = events.filter((e) => e.kind === "llm.response");
    expect(responses.length).toBeGreaterThanOrEqual(1);
    for (const r of responses) {
      expect(r.data.error).toBeTypeOf("string");
      expect(r.data.tokens_out).toBe(0);
      expect(r.agent.id).toBe("failing-agent");
    }
    if (modern) expect(responses[0].data.error).toBe("AI_APICallError");
  });

  it("keeps the workflow and its step on the agent's events", async () => {
    const { events } = await replay(fixture.scenarios.workflow!.events);
    expect(events.length).toBe(6);
    for (const e of events) {
      expect(e.agent.id).toBe("payroll-agent");
      expect(e.data.workflow).toBe("payroll-desk");
      expect(e.data.step).toBe("ask-payroll");
    }
  });

  it("marks content Mastra withheld", async () => {
    const { events } = await replay(fixture.scenarios.hidden!.events);
    const requests = events.filter((e) => e.kind === "llm.request");
    expect(requests.length).toBe(2);
    for (const e of events) expect(e.data.content_withheld).toBe(true);
  });

  it("ignores spans that are not calls", async () => {
    const { exporter } = await replay(fixture.scenarios.workflow!.events);
    // agent run, generation, workflow run and step, generic spans.
    expect(exporter.stats.spansIgnored).toBeGreaterThanOrEqual(4);
  });
});

describe("Mastra with model_inference spans", () => {
  const fixture = capture("1.91.0");

  it("declares MCP tools with their server and tool name", async () => {
    const { events } = await replay(fixture.scenarios.mcp!.events);
    const call = events.find((e) => e.kind === "mcp.call");
    expect(call.data).toMatchObject({ server: "notes", tool: "search_notes", server_version: "1.0.0" });
    expect(call.agent.id).toBe("notes-agent");
    expect(JSON.stringify(events)).not.toContain("MCP-");
  });

  it("does not declare a model step twice when it has inference spans", async () => {
    const s = fixture.scenarios["model-error"]!;
    const { events } = await replay(s.events);
    const inferences = s.events.filter((e) => e.type === "span_ended" && e.exportedSpan.type === "model_inference").length;
    expect(events.filter((e) => e.kind === "llm.request")).toHaveLength(inferences);
  });

  it("falls back to the step when the inference spans were not seen", async () => {
    const s = fixture.scenarios.generate!;
    const { events } = await replay(s.events.filter((e) => e.exportedSpan.type !== "model_inference"));
    expect(events.filter((e) => e.kind === "llm.request")).toHaveLength(2);
  });

  it("uses the parent entity when the agent run start was missed", async () => {
    const s = fixture.scenarios.generate!;
    const { events } = await replay(s.events.filter((e) => e.type === "span_ended"));
    expect(events.length).toBe(6);
    expect(events.every((e) => e.agent.id === "payroll-agent")).toBe(true);
  });

  it("reads the agent from the workflow, then the default", async () => {
    const s = capture("1.91.0").scenarios.workflow!;
    let r = await replay(s.events, { agentFrom: ["workflow"] });
    expect(r.events.every((e) => e.agent.id === "payroll-desk")).toBe(true);
    r = await replay(s.events.filter((e) => e.type === "span_ended"), { agentFrom: ["workflow"], defaultAgentId: "fallback" });
    expect(r.events.every((e) => e.agent.id === "fallback")).toBe(true);
  });

  it("follows span updates", async () => {
    const s = fixture.scenarios.generate!;
    const updated = s.events.map((e) => (e.type === "span_started" ? { ...e, type: "span_updated" } : e));
    const { events } = await replay(updated);
    expect(events.length).toBe(6);
  });

  it("accepts the exportTracingEvent entry point of older releases", async () => {
    const transport = new MemoryTransport();
    const exporter = new UndeniaExporter({ clientFactory: memoryFactory(transport) });
    for (const e of fixture.scenarios.generate!.events) await exporter.exportTracingEvent(e);
    expect(await exporter.drain()).toBe(true);
    await exporter.flush();
    expect(transport.events.length).toBe(6);
    exporter.init();
    await exporter.shutdown();
    expect(exporter.stats.sent).toBe(6);
    expect(exporter.stats.clients).toBe(0);
  });
});

describe("failure isolation", () => {
  const events = capture("1.91.0").scenarios.generate!.events;

  it("counts a broken client factory and reports it", async () => {
    const onError = vi.fn();
    const exporter = new UndeniaExporter({
      clientFactory: () => {
        throw new Error("no socket");
      },
      onError,
    });
    for (const e of events) expect(() => exporter.onTracingEvent(e)).not.toThrow();
    expect(exporter.stats.errors).toBe(3);
    expect(onError).toHaveBeenCalledWith("@undenia/mastra: Error");
    await exporter.shutdown();
  });

  it("survives a throwing onError callback and malformed events", async () => {
    const exporter = new UndeniaExporter({
      clientFactory: () => {
        throw new TypeError("boom");
      },
      onError: () => {
        throw new Error("callback broke");
      },
    });
    for (const e of events) exporter.onTracingEvent(e);
    exporter.onTracingEvent(null as never);
    exporter.onTracingEvent({ type: "span_ended", exportedSpan: { id: 1 } } as never);
    await expect(exporter.exportTracingEvent({ type: "span_ended" } as never)).resolves.toBeUndefined();
    expect(exporter.stats.errors).toBe(6);
    expect(exporter.stats.lastError).toBe("@undenia/mastra: TypeError");
  });

  it("does not wait for a transport that never answers", async () => {
    const hanging: Transport = { send: () => new Promise(() => undefined) };
    const exporter = new UndeniaExporter({ clientFactory: (id, name) => new Client({ agentId: id, agentName: name, transport: hanging, flushIntervalMs: 1 }) });
    const started = performance.now();
    for (const e of events) exporter.onTracingEvent(e);
    expect(performance.now() - started).toBeLessThan(500);
    expect(await exporter.drain(50)).toBe(false);
  });

  it("chains the number of dropped events with the next ones", async () => {
    const transport = new MemoryTransport();
    const exporter = new UndeniaExporter({
      clientFactory: (id, name) => new Client({ agentId: id, agentName: name, transport, queueSize: 1, flushIntervalMs: 1000 }),
    });
    for (const e of events) exporter.onTracingEvent(e);
    expect(exporter.stats.droppedQueueFull).toBeGreaterThan(0);
    await exporter.flush();
    for (const e of events) exporter.onTracingEvent(e);
    await exporter.shutdown();
    expect(transport.events.some((e) => e.data.connector_dropped > 0)).toBe(true);
  });

  it("keeps a bounded number of clients and counts the retired ones", async () => {
    const transport = new MemoryTransport();
    const exporter = new UndeniaExporter({ clientFactory: memoryFactory(transport), maxClients: 1 });
    const fixture = capture("1.91.0");
    for (const name of ["generate", "model-error", "mcp"]) for (const e of fixture.scenarios[name]!.events) exporter.onTracingEvent(e);
    expect(exporter.stats.clients).toBe(1);
    await exporter.shutdown();
    expect(exporter.stats.sent).toBe(transport.events.length);
    expect(new Set(transport.events.map((e) => e.agent.id))).toEqual(new Set(["payroll-agent", "failing-agent", "notes-agent"]));
  });
});

describe("options", () => {
  it("rejects invalid options", () => {
    expect(() => new UndeniaExporter({ agentFrom: ["team" as never] })).toThrow(RangeError);
    expect(() => new UndeniaExporter({ defaultAgentId: "" })).toThrow(RangeError);
    expect(() => new UndeniaExporter({ maxClients: 0 })).toThrow(RangeError);
  });

  it("builds SDK clients from the endpoint and token", async () => {
    const errors: string[] = [];
    const exporter = new UndeniaExporter({
      endpoint: "unix:///nonexistent/undenia.sock",
      token: "t",
      onError: (m) => errors.push(m),
      clientOptions: { maxRetries: 0, flushIntervalMs: 1 },
    });
    for (const e of capture("1.91.0").scenarios.generate!.events) exporter.onTracingEvent(e);
    expect(exporter.stats.queued).toBe(6);
    await exporter.shutdown(2000);
    expect(exporter.stats.droppedAfterRetries).toBe(6);
    expect(errors.length).toBeGreaterThan(0);
  });

  it("uses the default endpoint when none is given", async () => {
    const exporter = new UndeniaExporter({ clientOptions: { maxRetries: 0 } });
    expect(exporter.name).toBe("undenia");
    await exporter.shutdown();
  });

  it("reads the installed Mastra version", () => {
    expect(mastraVersion()).toMatch(/^1\.\d+\.\d+/);
  });
});
