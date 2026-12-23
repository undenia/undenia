// SPDX-License-Identifier: Apache-2.0
/** Strict mode against the real `@openai/agents` and a fake provider. */
import { fileURLToPath } from "node:url";

import * as agentsSdk from "@openai/agents";
import { Agent, MCPServerStdio, OpenAIProvider, Runner, setTraceProcessors, type TracingProcessor } from "@openai/agents";
import OpenAI from "openai";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { UndeniaTracingProcessor } from "../src/index.js";
import { ANSWER_TEXT, FakeOpenAI, TOOL_ARG_VALUE } from "./fakeOpenAI.js";
import { GatedTransport, lookup, memoryFactory, model, PROMPT, RESULT, runScenario, toolRuns } from "./helpers.js";

const SECRETS = [PROMPT, "carol", ANSWER_TEXT, "sunny", TOOL_ARG_VALUE, "bob", RESULT, "MCP-RESULT-MARK"];

let fake: FakeOpenAI;
let url: string;
let before: TracingProcessor[];

beforeAll(async () => {
  fake = new FakeOpenAI();
  url = await fake.start();
  const getter = (agentsSdk as { getTraceProcessors?: () => readonly TracingProcessor[] }).getTraceProcessors;
  before = getter ? [...getter()] : [];
});
afterAll(async () => {
  await fake.stop();
});
beforeEach(() => {
  toolRuns.lookup = 0;
});
afterEach(() => {
  setTraceProcessors(before);
});

function install(refuse: (event: any) => boolean = () => false, strict = true) {
  const transport = new GatedTransport(refuse);
  const errors: string[] = [];
  const proc = new UndeniaTracingProcessor({
    clientFactory: memoryFactory(transport),
    strict,
    strictTimeoutMs: 1000,
    onError: (m) => errors.push(m),
  });
  setTraceProcessors([proc]);
  return { transport, proc, errors };
}

function noLeak(transport: GatedTransport) {
  for (const s of SECRETS) expect(transport.raw).not.toContain(s);
}

/** Each call declared once before it ran, and its response linked to that declaration. */
function recordedOnce(events: any[], llmCalls: number, toolCalls: number) {
  const requests = events.filter((e) => e.kind === "llm.request");
  const responses = events.filter((e) => e.kind === "llm.response");
  const calls = events.filter((e) => e.kind === "mcp.call");
  const results = events.filter((e) => e.kind === "mcp.result");
  expect(requests).toHaveLength(llmCalls);
  expect(responses).toHaveLength(llmCalls);
  expect(calls).toHaveLength(toolCalls);
  expect(results).toHaveLength(toolCalls);
  for (const e of [...requests, ...responses, ...calls, ...results]) expect(e.data.declared_before_call).toBe(true);
  expect(new Set(responses.map((e) => e.data.request_id))).toEqual(new Set(requests.map((e) => e.data.request_id)));
  expect(new Set(results.map((e) => e.data.call_id))).toEqual(new Set(calls.map((e) => e.data.call_id)));
  for (const r of responses) {
    const q = requests.find((e) => e.data.request_id === r.data.request_id);
    // The declaration was accepted before the response existed.
    expect(events.indexOf(q)).toBeLessThan(events.indexOf(r));
    expect(r.agent.id).toBe(q.agent.id);
  }
}

describe("strict mode, real runs", () => {
  it.each([
    ["responses", false],
    ["responses", true],
    ["chat", false],
    ["chat", true],
  ] as const)("Undenia up, %s, stream %s: every call declared before it runs, recorded once", async (api, stream) => {
    const { transport, proc, errors } = install();
    expect(await runScenario(url, { api, stream, wrap: (m) => proc.wrapModel(m, "gpt-test") })).toBe(ANSWER_TEXT);
    await proc.flush();
    const events = transport.events;
    recordedOnce(events, 3, 1);
    const call = events.find((e) => e.kind === "mcp.call");
    expect(call.agent.id).toBe("Weather specialist");
    expect(call.data).toMatchObject({ server: "openai-agents:local", tool: "lookup" });
    expect(events.find((e) => e.kind === "llm.request").data).toMatchObject({
      api: api === "responses" ? "responses" : "chat_completions",
      model: "gpt-test",
    });
    expect(events.some((e) => e.data.handoff_from === "Triage")).toBe(true);
    expect(proc.stats).toMatchObject({ strictDeclared: 4, strictRefused: 0, strictUnmatched: 0, errors: 0 });
    expect(errors).toEqual([]);
    expect(toolRuns.lookup).toBe(1);
    noLeak(transport);
  });

  it("Undenia down: no model request is sent, no tool runs", async () => {
    const { transport, proc } = install(() => true);
    const sent = fake.seenModels.length;
    expect(await runScenario(url, { api: "responses", wrap: (m) => proc.wrapModel(m) })).toBe("UndeniaStrictModeError");
    expect(fake.seenModels.length).toBe(sent);
    expect(toolRuns.lookup).toBe(0);
    await proc.flush();
    expect(transport.events).toEqual([]);
    expect(proc.stats).toMatchObject({ strictDeclared: 0, strictRefused: 1 });
  });

  it("Undenia down, streamed run: refused the same way", async () => {
    const { proc } = install(() => true);
    const sent = fake.seenModels.length;
    expect(await runScenario(url, { api: "chat", stream: true, wrap: (m) => proc.wrapModel(m) })).toBe("UndeniaStrictModeError");
    expect(fake.seenModels.length).toBe(sent);
  });

  it.each([false, true])("tool call refused (stream %s): the tool never runs", async (stream) => {
    const { transport, proc } = install((e) => e.kind === "mcp.call");
    expect(await runScenario(url, { api: "responses", stream, wrap: (m) => proc.wrapModel(m) })).toBe("UndeniaStrictModeError");
    expect(toolRuns.lookup).toBe(0);
    await proc.flush();
    const events = transport.events;
    // The two model calls that ran are recorded once each; the tool is not.
    recordedOnce(events, 2, 0);
    expect(proc.stats.strictRefused).toBe(1);
  });

  it("strict mode off: the wrapper changes nothing", async () => {
    const { transport, proc } = install(() => true, false);
    expect(await runScenario(url, { api: "chat", wrap: (m) => proc.wrapModel(m) })).toBe(ANSWER_TEXT);
    await proc.flush();
    const events = transport.events;
    expect(events).toHaveLength(8);
    expect(events.every((e) => !("declared_before_call" in e.data))).toBe(true);
    expect(proc.stats).toMatchObject({ strictDeclared: 0, strictRefused: 0 });
  });

  it("strict mode without a wrapped model: calls run, recorded whole, flagged", async () => {
    const { transport, proc, errors } = install(() => true);
    expect(await runScenario(url, { api: "chat" })).toBe(ANSWER_TEXT);
    await proc.flush();
    expect(transport.events).toHaveLength(8);
    expect(proc.stats.strictUnmatched).toBe(4);
    expect(errors).toHaveLength(1);
    expect(errors[0]).toContain("without a strict-mode declaration");
  });

  it("model provider: agents whose model is a name", async () => {
    const { transport, proc } = install();
    const openAIClient = new OpenAI({ baseURL: url, apiKey: "test-key-not-secret", maxRetries: 0 });
    const provider = proc.modelProvider(new OpenAIProvider({ openAIClient, useResponses: true }));
    const agent = new Agent({ name: "Named", model: "gpt-named", tools: [lookup] });
    const runner = new Runner({ modelProvider: provider, workflowName: "named-desk" });
    const result = await runner.run(agent, PROMPT);
    expect(result.finalOutput).toBe(ANSWER_TEXT);
    await proc.flush();
    recordedOnce(transport.events, 2, 1);
    expect(transport.events[0]).toMatchObject({ agent: { id: "Named" }, data: { model: "gpt-named", workflow: "named-desk" } });
  });

  it("tracing disabled: still gated", async () => {
    const { transport, proc } = install(() => true);
    const agent = new Agent({ name: "Quiet", model: proc.wrapModel(model(url, "responses")), tools: [lookup] });
    const runner = new Runner({ tracingDisabled: true });
    await expect(runner.run(agent, PROMPT)).rejects.toThrow("strict mode");
    expect(toolRuns.lookup).toBe(0);
    await proc.flush();
    expect(transport.events).toEqual([]);
  });

  it("MCP server tool over stdio: declared with its server label", async () => {
    const { transport, proc } = install();
    const server = new MCPServerStdio({
      name: "notes",
      command: process.execPath,
      args: [fileURLToPath(new URL("mcpServer.mjs", import.meta.url))],
    });
    await server.connect();
    try {
      const agent = new Agent({ name: "Notes", model: proc.wrapModel(model(url, "responses")), mcpServers: [server] });
      const result = await new Runner().run(agent, PROMPT);
      expect(result.finalOutput).toBe(ANSWER_TEXT);
    } finally {
      await server.close();
    }
    await proc.flush();
    const events = transport.events;
    const declared = events.find((e) => e.kind === "mcp.call" && e.data.declared_before_call);
    expect(declared.data).toMatchObject({ server: "notes", tool: "search_notes" });
    const result = events.find((e) => e.kind === "mcp.result" && e.data.call_id === declared.data.call_id);
    expect(result.data).toMatchObject({ server: "notes", tool: "search_notes", declared_before_call: true });
    // The listing runs no tool: recorded whole, not gated.
    const listing = events.filter((e) => e.data.tool === "tools/list");
    expect(listing.length).toBeGreaterThan(0);
    expect(listing.every((e) => !("declared_before_call" in e.data))).toBe(true);
    expect(events.filter((e) => e.data.tool === "search_notes")).toHaveLength(2);
    noLeak(transport);
  });
});
