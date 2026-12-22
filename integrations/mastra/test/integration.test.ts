// SPDX-License-Identifier: Apache-2.0
// A real Mastra (agents, tools, a workflow, MCP) against the fake provider.
import type { ObservabilityExporter } from "@mastra/core/observability";
import { Client, type Transport } from "@undenia/sdk";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { UndeniaExporter } from "../src/index.js";
import { ANSWER_TEXT, startFakeProvider } from "./support/fake-provider.mjs";
import { buildMastra, mcpSupported, runScenario, SCENARIOS, startMcp } from "./support/mastra.mjs";
import { MemoryTransport, memoryFactory } from "./helpers.js";

// The exporter satisfies Mastra's own interface (checked by tsc on the locked release).
const typed: ObservabilityExporter = new UndeniaExporter({ clientFactory: memoryFactory(new MemoryTransport()) });


const MARKERS = ["PROMPT-MARK", "INSTRUCTIONS-MARK", "RESULT-MARK", "BOOM-MARK", "ARG-MARK", "ANSWER-MARK", "WF-INPUT-MARK", "MCP-RESULT", "carol", "dave", "eve's", "test-key-not-secret"];

let provider: Awaited<ReturnType<typeof startFakeProvider>>;
let mcp: Awaited<ReturnType<typeof startMcp>> | undefined;

beforeAll(async () => {
  provider = await startFakeProvider();
  if (mcpSupported()) mcp = await startMcp();
});

afterAll(async () => {
  await mcp?.disconnect();
  await provider.close();
});

const settle = () => new Promise((r) => setTimeout(r, 200));

async function run(name: string, exporter: UndeniaExporter) {
  const mastra = buildMastra({ providerUrl: provider.url, exporters: [exporter], mcpTools: mcp?.tools });
  const outcome = await runScenario(mastra, name);
  await settle();
  await exporter.flush();
  return outcome;
}

const expected: Record<string, { llm: number; tools: number; agent: string }> = {
  generate: { llm: 2, tools: 1, agent: "payroll-agent" },
  stream: { llm: 2, tools: 1, agent: "payroll-agent" },
  "tool-error": { llm: 2, tools: 1, agent: "payroll-agent" },
  workflow: { llm: 2, tools: 1, agent: "payroll-agent" },
  hidden: { llm: 2, tools: 1, agent: "payroll-agent" },
  mcp: { llm: 2, tools: 1, agent: "notes-agent" },
};

describe("a real Mastra with the Undenia exporter", () => {
  it("is a Mastra exporter", () => {
    expect(typed.name).toBe("undenia");
  });

  const names = [...SCENARIOS, ...(mcpSupported() ? ["mcp"] : [])];

  it.each(names)("records the %s scenario", async (name) => {
    const transport = new MemoryTransport();
    const exporter = new UndeniaExporter({ clientFactory: memoryFactory(transport) });
    const outcome = await run(name, exporter);
    const events = transport.events;
    expect(exporter.stats.errors).toBe(0);
    for (const m of MARKERS) expect(transport.raw).not.toContain(m);
    for (const e of events) {
      expect(["llm.request", "llm.response", "mcp.call", "mcp.result"]).toContain(e.kind);
      expect(e.data.via.name).toBe("mastra");
      expect(e.data.via.version).toMatch(/^1\./);
    }
    const llm = events.filter((e) => e.kind === "llm.request").length;
    const tools = events.filter((e) => e.kind === "mcp.call").length;
    if (name === "model-error") {
      expect(outcome).toMatch(/^error:/);
      expect(llm).toBeGreaterThanOrEqual(1);
      expect(events.filter((e) => e.kind === "llm.response").every((e) => typeof e.data.error === "string")).toBe(true);
      expect(events.every((e) => e.agent.id === "failing-agent")).toBe(true);
      return;
    }
    if (name === "workflow") expect(outcome).toBe("success");
    else expect(outcome).toBe(ANSWER_TEXT);
    const want = expected[name]!;
    expect(llm).toBe(want.llm);
    expect(tools).toBe(want.tools);
    expect(events.every((e) => e.agent.id === want.agent)).toBe(true);
    if (name === "tool-error") expect(events.find((e) => e.kind === "mcp.result").data.error).toBeTypeOf("string");
    if (name === "workflow") expect(events.every((e) => e.data.workflow === "payroll-desk" && e.data.step === "ask-payroll")).toBe(true);
    if (name === "hidden") expect(events.every((e) => e.data.content_withheld === true)).toBe(true);
    if (name === "mcp") expect(events.find((e) => e.kind === "mcp.call").data).toMatchObject({ server: "notes", tool: "search_notes" });
  });
});

describe("Undenia never breaks or slows Mastra", () => {
  it("answers when the sensor is unreachable", async () => {
    const errors: string[] = [];
    const exporter = new UndeniaExporter({
      endpoint: "unix:///nonexistent/undenia.sock",
      onError: (m) => errors.push(m),
      clientOptions: { maxRetries: 0, flushIntervalMs: 1 },
    });
    expect(await run("generate", exporter)).toBe(ANSWER_TEXT);
    await exporter.shutdown(2000);
    expect(exporter.stats.droppedAfterRetries).toBe(6);
  });

  it("answers when the connector itself fails", async () => {
    const exporter = new UndeniaExporter({
      clientFactory: () => {
        throw new Error("broken");
      },
    });
    expect(await run("stream", exporter)).toBe(ANSWER_TEXT);
    expect(exporter.stats.errors).toBe(3);
  });

  it("does not wait for a transport that hangs", async () => {
    const baseline = new UndeniaExporter({ clientFactory: memoryFactory(new MemoryTransport()) });
    const hanging: Transport = { send: () => new Promise(() => undefined) };
    const exporter = new UndeniaExporter({ clientFactory: (id, name) => new Client({ agentId: id, agentName: name, transport: hanging, flushIntervalMs: 1 }) });
    const mastraBase = buildMastra({ providerUrl: provider.url, exporters: [baseline] });
    const mastraHang = buildMastra({ providerUrl: provider.url, exporters: [exporter] });
    await runScenario(mastraBase, "generate"); // warm-up
    let t = performance.now();
    expect(await runScenario(mastraBase, "generate")).toBe(ANSWER_TEXT);
    const base = performance.now() - t;
    t = performance.now();
    expect(await runScenario(mastraHang, "generate")).toBe(ANSWER_TEXT);
    const hang = performance.now() - t;
    expect(hang).toBeLessThan(base + 1000);
    expect(exporter.stats.queued).toBe(6);
  });
});
