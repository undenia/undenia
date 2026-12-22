// SPDX-License-Identifier: Apache-2.0
import { fileURLToPath } from "node:url";

import * as agentsSdk from "@openai/agents";
import { Agent, MCPServerStdio, run, setTraceProcessors, type TracingProcessor } from "@openai/agents";
import { Client, TransportError } from "@undenia/sdk";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";

import { UndeniaTracingProcessor } from "../src/index.js";
import { ANSWER_TEXT, FakeOpenAI, TOOL_ARG_VALUE } from "./fakeOpenAI.js";
import { lookup, MemoryTransport, memoryFactory, model, PROMPT, RESULT, runScenario } from "./helpers.js";

const SECRETS = [PROMPT, "carol", ANSWER_TEXT, "sunny", TOOL_ARG_VALUE, "bob", RESULT, "BOOM-MARK", "MCP-RESULT-MARK", "bad request"];

let fake: FakeOpenAI;
let url: string;
let before: TracingProcessor[];

beforeAll(async () => {
  fake = new FakeOpenAI();
  url = await fake.start();
  // getTraceProcessors() appeared in 0.2x; older SDKs start with no processor in tests.
  const getter = (agentsSdk as { getTraceProcessors?: () => readonly TracingProcessor[] }).getTraceProcessors;
  before = getter ? [...getter()] : [];
});
afterAll(async () => {
  await fake.stop();
});
afterEach(() => {
  setTraceProcessors(before);
});

function install() {
  const transport = new MemoryTransport();
  const proc = new UndeniaTracingProcessor({ clientFactory: memoryFactory(transport) });
  setTraceProcessors([proc]);
  return { transport, proc };
}

function noLeak(transport: MemoryTransport) {
  for (const s of SECRETS) expect(transport.raw).not.toContain(s);
}

describe("real @openai/agents runs against a fake provider", () => {
  it.each([
    ["responses", false],
    ["responses", true],
    ["chat", false],
    ["chat", true],
  ] as const)("%s, stream %s: handoff and function tool", async (api, stream) => {
    const { transport, proc } = install();
    expect(await runScenario(url, { api, stream })).toBe(ANSWER_TEXT);
    await proc.flush();
    const events = transport.events;
    const kinds = events.map((e) => e.kind);
    expect(kinds.filter((k) => k === "llm.request")).toHaveLength(3);
    expect(kinds.filter((k) => k === "mcp.call")).toHaveLength(1);
    const call = events.find((e) => e.kind === "mcp.call");
    expect(call.agent.id).toBe("Weather specialist");
    expect(call.data).toMatchObject({ server: "openai-agents:local", tool: "lookup" });
    const first = events.find((e) => e.agent.id === "Triage");
    expect(first.kind).toBe("llm.request");
    expect(first.data.api).toBe(api === "responses" ? "responses" : "chat_completions");
    expect(events.some((e) => e.data.handoff_from === "Triage")).toBe(true);
    expect(events.every((e) => !("content_withheld" in e.data))).toBe(true);
    noLeak(transport);
  });

  it("sensitive data off: content_withheld", async () => {
    const { transport, proc } = install();
    await runScenario(url, { api: "chat", sensitive: false });
    await proc.flush();
    expect(transport.events.length).toBe(8);
    expect(transport.events.every((e) => e.data.content_withheld === true)).toBe(true);
    noLeak(transport);
  });

  it("failed model call and failed tool", async () => {
    const { transport, proc } = install();
    expect(await runScenario(url, { api: "responses", fail: true, tool: "none" })).not.toBe(ANSWER_TEXT);
    await runScenario(url, { api: "chat", tool: "broken" });
    await proc.flush();
    const events = transport.events;
    const failed = events.find((e) => e.kind === "llm.response" && e.agent.id === "Triage");
    expect(failed.data.error).toBeDefined();
    expect(events.find((e) => e.kind === "mcp.result").data.error).toBe("Error running tool (non-fatal)");
    noLeak(transport);
  });

  it("guardrail tripwire", async () => {
    const { transport, proc } = install();
    const outcome = await runScenario(url, {
      api: "responses",
      guardrails: [{ name: "no_weather", execute: () => Promise.resolve({ outputInfo: null, tripwireTriggered: true }) }],
    });
    expect(outcome).toBe("InputGuardrailTripwireTriggered");
    await proc.flush();
    const approvals = transport.events.filter((e) => e.kind === "approval.decided");
    expect(approvals).toHaveLength(1);
    expect(approvals[0].agent.id).toBe("Triage");
    expect(approvals[0].data).toMatchObject({ approver: "guardrail:no_weather", decision: "denied" });
  });

  it("MCP server tool over stdio", async () => {
    const { transport, proc } = install();
    const server = new MCPServerStdio({
      name: "notes",
      command: process.execPath,
      args: [fileURLToPath(new URL("mcpServer.mjs", import.meta.url))],
    });
    await server.connect();
    try {
      const agent = new Agent({ name: "Notes", model: model(url, "responses"), mcpServers: [server] });
      const result = await run(agent, PROMPT);
      expect(result.finalOutput).toBe(ANSWER_TEXT);
    } finally {
      await server.close();
    }
    await proc.flush();
    const calls = transport.events.filter((e) => e.kind === "mcp.call");
    expect(new Set(calls.map((e) => e.data.tool))).toEqual(new Set(["tools/list", "search_notes"]));
    expect(calls.every((e) => e.data.server === "notes")).toBe(true);
    noLeak(transport);
  });

  it("Undenia down never breaks or slows the run", async () => {
    const agent = new Agent({ name: "Solo", model: model(url, "responses"), tools: [lookup] });
    setTraceProcessors([]);
    let started = Date.now();
    await run(agent, PROMPT);
    const baseline = Date.now() - started;
    const proc = new UndeniaTracingProcessor({
      clientFactory: (agentId) =>
        new Client({
          agentId,
          maxRetries: 1,
          backoffBaseMs: 5,
          transport: {
            send: () =>
              new Promise((_, reject) =>
                setTimeout(() => {
                  reject(new TransportError("down", true));
                }, 200),
              ),
          },
        }),
    });
    setTraceProcessors([proc]);
    started = Date.now();
    const result = await run(agent, PROMPT);
    expect(result.finalOutput).toBe(ANSWER_TEXT);
    expect(Date.now() - started).toBeLessThan(baseline + 150);
    await proc.close(100);
  });
});
