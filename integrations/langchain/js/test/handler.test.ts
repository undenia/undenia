// SPDX-License-Identifier: Apache-2.0
// The handler against a real LangChain.js and LangGraph.js, with fake chat models (no network).
import { BaseCallbackHandler } from "@langchain/core/callbacks/base";
import { AIMessage, HumanMessage } from "@langchain/core/messages";
import { ChatPromptTemplate } from "@langchain/core/prompts";
import { tool } from "@langchain/core/tools";
import { FakeListChatModel, FakeStreamingChatModel } from "@langchain/core/utils/testing";
import { END, MessagesAnnotation, START, StateGraph } from "@langchain/langgraph";
import { ToolNode, toolsCondition } from "@langchain/langgraph/prebuilt";
import { Client, contentSha256, type Transport, TransportError } from "@undenia/sdk";
import { afterEach, describe, expect, it, vi } from "vitest";
import { z } from "zod";

import { defaultHandler, handlerFromEnv, UndeniaCallbackHandler, undeniaConfig, withMcpServer, type WithMetadata } from "../src/index.js";
import * as mapping from "../src/mapping.js";
import { eventsOf, memoryHandler, MemoryTransport, probeLangChain, ScriptedChatModel } from "./helpers.js";

// Recent @langchain/core releases report their version and the tool call id; 1.0.0 does not.
const reports = await probeLangChain();

const PROMPT = "summarise the payroll file for alice";
const ANSWER = "alice earns ZQXSALARY monthly";

function assertNoContent(transport: MemoryTransport): void {
  for (const secret of ["payroll", "alice", "ZQXSALARY"]) expect(transport.wire).not.toContain(secret);
}

const lookupSalary = tool(async ({ employee }: { employee: string }) => `${employee}: ZQXSALARY`, {
  name: "lookup_salary",
  description: "Look up the salary of an employee.",
  schema: z.object({ employee: z.string() }),
});

const brokenTool = tool(
  async ({ query }: { query: string }): Promise<string> => {
    throw new Error(`cannot read ${query}`);
  },
  { name: "broken_tool", description: "Always fails.", schema: z.object({ query: z.string() }) },
);

function toolTurn(): ScriptedChatModel {
  return new ScriptedChatModel([
    new AIMessage({ content: "", tool_calls: [{ name: "lookup_salary", args: { employee: "alice" }, id: "call_1", type: "tool_call" }] }),
    new AIMessage(ANSWER),
  ]);
}

function reactGraph(model: ScriptedChatModel, name?: string) {
  const builder = new StateGraph(MessagesAnnotation)
    .addNode("agent", async (state) => ({ messages: [await model.invoke(state.messages)] }))
    .addNode("tools", new ToolNode([lookupSalary]))
    .addEdge(START, "agent")
    .addConditionalEdges("agent", toolsCondition)
    .addEdge("tools", "agent");
  return name ? builder.compile({ name }) : builder.compile();
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("chat models", () => {
  it("records invoke", async () => {
    const { handler, transport } = memoryHandler();
    const model = new FakeListChatModel({ responses: [ANSWER] });
    const reply = await model.invoke([new HumanMessage(PROMPT)], { callbacks: [handler] });
    expect(reply.content).toBe(ANSWER);
    const [req, resp] = await eventsOf(handler, transport);
    expect([req!.kind, resp!.kind]).toEqual(["llm.request", "llm.response"]);
    expect(req!.agent.id).toBe("tests");
    expect(req!.data.body_sha256).toBe(contentSha256([{ type: "human", content: PROMPT }]));
    expect(resp!.data.body_sha256).toBe(contentSha256({ type: "ai", content: ANSWER }));
    expect(req!.data.request_id).toBe(resp!.data.request_id);
    expect(req!.data.provider).toBe("FakeListChatModel");
    expect(req!.data.call_type).toBe("chat");
    expect(req!.data.via.name).toBe("langchain");
    if (reports.versions) expect(req!.data.via.version).toMatch(/^1\./);
    else expect(req!.data.via).toEqual({ name: "langchain" });
    expect(req!.data.source).toBeUndefined();
    expect(resp!.data.stream).toBeUndefined();
    expect(handler.stats.llmCalls).toBe(1);
    assertNoContent(transport);
  });

  it("hashes a stream like an invoke", async () => {
    const { handler, transport } = memoryHandler();
    const model = new FakeStreamingChatModel({ responses: [new AIMessage(ANSWER)], sleep: 0 });
    for await (const _ of await model.stream([new HumanMessage(PROMPT)], { callbacks: [handler] })) {
      // consume
    }
    const [req, resp] = await eventsOf(handler, transport);
    expect(resp!.data.stream).toBe(true);
    expect(resp!.data.body_sha256).toBe(contentSha256({ type: "ai", content: ANSWER }));
    expect(req!.data.body_sha256).toBe(contentSha256([{ type: "human", content: PROMPT }]));
    assertNoContent(transport);
  });

  it("records a failing model with the error class only", async () => {
    class ProviderError extends Error {}
    class Failing extends FakeListChatModel {
      override _generate(): Promise<never> {
        return Promise.reject(new ProviderError(`refused ${PROMPT}`));
      }
    }
    const { handler, transport } = memoryHandler();
    await expect(new Failing({ responses: ["x"] }).invoke(PROMPT, { callbacks: [handler] })).rejects.toThrow(ProviderError);
    const [req, resp] = await eventsOf(handler, transport);
    expect(resp!.data.error).toBe("ProviderError");
    expect(resp!.data.request_id).toBe(req!.data.request_id);
    expect(resp!.data.body_sha256).toBe(contentSha256(new Uint8Array(0)));
    assertNoContent(transport);
  });

  it("pairs a batch and keeps the parent of a nested run", async () => {
    const { handler, transport } = memoryHandler();
    const chain = ChatPromptTemplate.fromMessages([["human", "{q}"]]).pipe(new FakeListChatModel({ responses: ["a", "b", "c"] }));
    await chain.batch([{ q: PROMPT }, { q: "two" }, { q: "three" }], { callbacks: [handler] });
    const events = await eventsOf(handler, transport);
    const reqs = events.filter((e) => e.kind === "llm.request");
    const resps = events.filter((e) => e.kind === "llm.response");
    expect(reqs).toHaveLength(3);
    expect(new Set(reqs.map((e) => e.data.request_id))).toEqual(new Set(resps.map((e) => e.data.request_id)));
    expect(reqs.every((e) => typeof e.data.parent_id === "string")).toBe(true);
    assertNoContent(transport);
  });

  it("uses the run name as agent", async () => {
    const { handler, transport } = memoryHandler();
    await new FakeListChatModel({ responses: ["ok"] }).withConfig({ runName: "triage-model" }).invoke("hi", { callbacks: [handler] });
    const [req] = await eventsOf(handler, transport);
    expect(req!.agent.id).toBe("triage-model");
  });

  it("records a text LLM run", () => {
    const { handler, transport } = memoryHandler();
    void handler.handleLLMStart({ lc: 1, type: "not_implemented", id: ["x", "FakeLLM"] }, ["p"], "r1");
    handler.handleLLMEnd({ generations: [[{ text: "t" }]], llmOutput: { tokenUsage: { promptTokens: 2, completionTokens: 1 } } }, "r1");
    return eventsOf(handler, transport).then(([req, resp]) => {
      expect(req!.data.call_type).toBe("llm");
      expect(req!.data.body_sha256).toBe(contentSha256("p"));
      expect([resp!.data.tokens_in, resp!.data.tokens_out]).toEqual([2, 1]);
    });
  });
});

describe("tools", () => {
  it("records local tools, errors and handled errors", async () => {
    const { handler, transport } = memoryHandler();
    await lookupSalary.invoke({ employee: "alice" }, { callbacks: [handler] });
    await expect(brokenTool.invoke({ query: "payroll" }, { callbacks: [handler] })).rejects.toThrow();
    const events = await eventsOf(handler, transport);
    expect(events.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result", "mcp.call", "mcp.result"]);
    expect(events[0]!.data.server).toBe("langchain:local");
    expect(events[0]!.data.tool).toBe("lookup_salary");
    expect(events[0]!.data.args_sha256).toBe(contentSha256({ employee: "alice" }));
    expect(events[1]!.data.result_sha256).toBe(contentSha256("alice: ZQXSALARY"));
    expect(events[3]!.data.error).toBe("Error");
    expect(handler.stats.toolCalls).toBe(2);
    assertNoContent(transport);
  });

  it("records the tool call id and an error turned into a ToolMessage", async () => {
    const { handler, transport } = memoryHandler();
    await lookupSalary.invoke({ name: "lookup_salary", args: { employee: "alice" }, id: "call_7", type: "tool_call" }, { callbacks: [handler] });
    void handler.handleToolStart({ lc: 1, type: "not_implemented", id: ["t"] }, "x", "r9", undefined, [], {}, "t");
    handler.handleToolEnd({ status: "error", content: "bad" }, "r9");
    const events = await eventsOf(handler, transport);
    expect(events[0]!.data.tool_call_id).toBe(reports.toolCallId ? "call_7" : undefined);
    expect(events[1]!.data.result_sha256).toBe(contentSha256({ type: "tool", content: "alice: ZQXSALARY", name: "lookup_salary", tool_call_id: "call_7" }));
    expect(events[3]!.data.tool_status).toBe("error");
  });

  it("names the MCP server of tagged tools", async () => {
    const { handler, transport } = memoryHandler();
    const readFile = tool(async () => "ZQXSALARY", { name: "read_file", description: "Read.", schema: z.object({ path: z.string() }) });
    const [marked] = withMcpServer([readFile], "filesystem");
    await marked!.invoke({ path: "/payroll" }, { callbacks: [handler] });
    const [call, result] = await eventsOf(handler, transport);
    expect(call!.data.server).toBe("filesystem");
    expect(result!.data.server).toBe("filesystem");
    expect(() => withMcpServer([readFile], "")).toThrow(RangeError);
    const bare: WithMetadata = {};
    expect(withMcpServer([bare], "s")[0]!.metadata).toEqual({ undenia_mcp_server: "s" });
    assertNoContent(transport);
  });
});

describe("LangGraph.js", () => {
  it("names the agent after the graph", async () => {
    const { handler, transport } = memoryHandler();
    const out = await reactGraph(toolTurn(), "hr-agent").invoke(
      { messages: [new HumanMessage(PROMPT)] },
      { callbacks: [handler], configurable: { thread_id: "user-alice" } },
    );
    expect(out.messages.at(-1)?.content).toBe(ANSWER);
    const events = await eventsOf(handler, transport);
    expect(events.map((e) => e.kind)).toEqual(["llm.request", "llm.response", "mcp.call", "mcp.result", "llm.request", "llm.response"]);
    expect(new Set(events.map((e) => e.agent.id))).toEqual(new Set(["hr-agent"]));
    expect(new Set(events.map((e) => e.data.langgraph_graph))).toEqual(new Set(["hr-agent"]));
    expect(events.map((e) => e.data.langgraph_node)).toEqual(["agent", "agent", "tools", "tools", "agent", "agent"]);
    expect(events[2]!.data.tool_call_id).toBe(reports.toolCallId ? "call_1" : undefined);
    expect(new Set(events.map((e) => e.data.thread_sha256))).toEqual(new Set([contentSha256("user-alice")]));
    expect(events[0]!.data.body_sha256).not.toBe(events[4]!.data.body_sha256);
    assertNoContent(transport);
  });

  it("names the agent after the innermost graph", async () => {
    const { handler, transport } = memoryHandler();
    const outer = new StateGraph(MessagesAnnotation)
      .addNode("research", reactGraph(toolTurn(), "researcher"))
      .addEdge(START, "research")
      .addEdge("research", END)
      .compile({ name: "supervisor" });
    await outer.invoke({ messages: [new HumanMessage(PROMPT)] }, { callbacks: [handler] });
    const events = await eventsOf(handler, transport);
    expect(events).toHaveLength(6);
    expect(new Set(events.map((e) => e.agent.id))).toEqual(new Set(["researcher"]));
  });

  it("falls back to the node for an unnamed graph when asked", async () => {
    const { handler, transport } = memoryHandler({ agentFrom: ["graph", "node"] });
    await reactGraph(toolTurn()).invoke({ messages: [new HumanMessage(PROMPT)] }, { callbacks: [handler] });
    const events = await eventsOf(handler, transport);
    expect(new Set(events.map((e) => `${e.kind}:${e.agent.id}`))).toEqual(
      new Set(["llm.request:agent", "llm.response:agent", "mcp.call:tools", "mcp.result:tools"]),
    );
  });

  it("works with undeniaConfig and streamed messages", async () => {
    const { handler, transport } = memoryHandler();
    const config = undeniaConfig("billing-team", { handler, agentName: "Billing team", config: { configurable: { thread_id: "t1" } } });
    for await (const _ of await reactGraph(toolTurn(), "hr-agent").stream({ messages: [new HumanMessage(PROMPT)] }, { ...config, streamMode: "messages" })) {
      // consume
    }
    const events = await eventsOf(handler, transport);
    expect(events).toHaveLength(6);
    expect(new Set(events.map((e) => e.agent.id))).toEqual(new Set(["billing-team"]));
    expect(new Set(events.map((e) => e.agent.name))).toEqual(new Set(["Billing team"]));
    assertNoContent(transport);
  });
});

describe("config helpers", () => {
  it("keeps existing callbacks", () => {
    class Other extends BaseCallbackHandler {
      name = "other";
    }
    const { handler } = memoryHandler();
    const other = new Other();
    const config = undeniaConfig(undefined, { handler, config: { callbacks: [other], tags: ["x"] } });
    expect(config.callbacks).toEqual([other, handler]);
    expect(config.tags).toEqual(["x"]);
    expect(config.metadata?.undenia_agent_id).toBeUndefined();
  });

  it("builds the default handler from the environment", () => {
    vi.stubEnv("UNDENIA_ENDPOINT", "https://gateway.invalid");
    const first = defaultHandler();
    expect(defaultHandler()).toBe(first);
    const config = undeniaConfig("a");
    expect(config.callbacks).toEqual([first]);
    const handler = handlerFromEnv({
      UNDENIA_ENDPOINT: "https://gateway.invalid",
      UNDENIA_TOKEN: "t",
      UNDENIA_LANGCHAIN_AGENT_FROM: "node, graph",
      UNDENIA_LANGCHAIN_DEFAULT_AGENT: "app",
    });
    expect(handler).toBeInstanceOf(UndeniaCallbackHandler);
    expect(handlerFromEnv({})).toBeInstanceOf(UndeniaCallbackHandler);
    vi.unstubAllEnvs();
  });
});

class Slow implements Transport {
  async send(): Promise<void> {
    await new Promise((r) => setTimeout(r, 2000));
    throw new TransportError("timeout", true);
  }
}

describe("failure isolation", () => {
  it("never breaks or slows the host when Undenia is down", async () => {
    const errors: string[] = [];
    const handler = new UndeniaCallbackHandler({
      clientFactory: (agentId) => new Client({ agentId, transport: new Slow(), queueSize: 4, maxRetries: 0, flushIntervalMs: 5 }),
      onError: (m) => errors.push(m),
    });
    const model = new FakeListChatModel({ responses: ["ok"] });
    const started = performance.now();
    for (let i = 0; i < 20; i++) {
      expect((await model.invoke("hi", { callbacks: [handler] })).content).toBe("ok");
      await lookupSalary.invoke({ employee: "x" }, { callbacks: [handler] });
    }
    expect(performance.now() - started).toBeLessThan(1500);
    expect(handler.stats.droppedQueueFull).toBeGreaterThan(0);
    expect(handler.stats.llmCalls).toBe(20);
  });

  it("chains connector_dropped after a loss", async () => {
    const transport = new MemoryTransport();
    const client = new Client({ agentId: "x", transport, queueSize: 1, flushIntervalMs: 60_000 });
    const handler = new UndeniaCallbackHandler({ client });
    await new FakeListChatModel({ responses: ["a"] }).invoke("hi", { callbacks: [handler] });
    expect(handler.stats.droppedQueueFull).toBe(1);
    await handler.flush();
    await new FakeListChatModel({ responses: ["b"] }).invoke("hi", { callbacks: [handler] });
    await handler.close();
    expect(transport.events.at(-1)!.data.connector_dropped).toBeGreaterThanOrEqual(1);
    expect(handler.stats.clients).toBe(1);
  });

  it("counts internal errors and never throws", async () => {
    const messages: string[] = [];
    const { handler } = memoryHandler({
      onError: (m) => {
        messages.push(m);
        throw new Error("callback bug");
      },
    });
    vi.spyOn(mapping, "hashValue").mockImplementation(() => {
      throw new TypeError("bug");
    });
    expect((await new FakeListChatModel({ responses: ["ok"] }).invoke("hi", { callbacks: [handler] })).content).toBe("ok");
    expect(await lookupSalary.invoke({ employee: "x" }, { callbacks: [handler] })).toContain("x");
    expect(handler.stats.errors).toBe(2);
    expect(handler.stats.lastError).toBe("@undenia/langchain: TypeError");
    handler.handleLLMEnd({ generations: [] }, "nope");
    handler.handleLLMError(new Error(), "nope");
    handler.handleToolEnd("x", "nope");
    handler.handleToolError(new Error(), "nope");
    expect(handler.stats.unmatchedEnds).toBe(6);
  });

  it("catches errors in end hooks and chain hooks", async () => {
    const { handler } = memoryHandler();
    const real = mapping.hashValue;
    let n = 0;
    vi.spyOn(mapping, "hashValue").mockImplementation((v) => {
      n++;
      if (n % 2 === 0) throw new Error("bug");
      return real(v);
    });
    await new FakeListChatModel({ responses: ["ok"] }).invoke("hi", { callbacks: [handler] });
    await lookupSalary.invoke({ employee: "x" }, { callbacks: [handler] });
    void handler.handleLLMStart({ lc: 1, type: "not_implemented", id: ["m"] }, ["p"], "e1");
    handler.handleLLMError(new Error("x"), "e1");
    void handler.handleToolStart({ lc: 1, type: "not_implemented", id: ["t"] }, "x", "e2");
    handler.handleToolError(new Error("x"), "e2");
    expect(handler.stats.errors).toBe(4);
    handler.handleChainStart(null as never, {}, "c1", undefined, {} as never);
    expect(handler.stats.errors).toBe(5);
    handler.handleChainError(new Error(), "c1");
    handler.handleChainEnd({}, "c1");
  });

  it("bounds its maps and evicts clients", async () => {
    const { handler, transport } = memoryHandler({ maxClients: 2 });
    for (const name of ["a", "b", "c", "a"]) {
      await new FakeListChatModel({ responses: ["x"] }).invoke("hi", { callbacks: [handler], metadata: { undenia_agent_id: name } });
    }
    await new Promise((r) => setTimeout(r, 50));
    expect(await handler.close()).toBe(true);
    expect(transport.events).toHaveLength(8);
    expect(handler.stats.queued).toBe(8);
    expect(handler.stats.clients).toBe(0);
    const chains = handler as unknown as { chains: Map<string, unknown>; pending: Map<string, unknown> };
    for (let i = 0; i < 20_005; i++) handler.handleChainStart({ lc: 1, type: "not_implemented", id: ["c"] }, {}, `c${i}`);
    expect(chains.chains.size).toBe(20_000);
    for (let i = 0; i < 10_002; i++) void handler.handleChatModelStart({ lc: 1, type: "not_implemented", id: ["m"] }, [[]], `m${i}`);
    expect(handler.stats.pendingEvicted).toBe(2);
    await handler.close();
  });

  it("validates its options and creates SDK clients itself", async () => {
    expect(() => new UndeniaCallbackHandler({ agentFrom: ["nope" as never] })).toThrow(RangeError);
    expect(() => new UndeniaCallbackHandler({ defaultAgentId: "" })).toThrow(RangeError);
    expect(() => new UndeniaCallbackHandler({ maxClients: 0 })).toThrow(RangeError);
    const handler = new UndeniaCallbackHandler({ endpoint: "https://gateway.invalid", token: "t", onError: () => undefined, clientOptions: { queueSize: 5 } });
    void handler.handleChatModelStart({ lc: 1, type: "not_implemented", id: ["m"] }, [[]], "x1");
    expect(handler.stats.clients).toBe(1);
    expect(handler.stats.queued).toBe(1);
    await handler.close(10);
  });

  it("pairs concurrent runs", async () => {
    const { handler, transport } = memoryHandler();
    const model = new FakeListChatModel({ responses: ["x"] });
    await Promise.all(Array.from({ length: 50 }, (_, i) => model.invoke(`q${i}`, { callbacks: [handler] })));
    const events = await eventsOf(handler, transport);
    const reqs = new Set(events.filter((e) => e.kind === "llm.request").map((e) => e.data.request_id));
    const resps = new Set(events.filter((e) => e.kind === "llm.response").map((e) => e.data.request_id));
    expect(reqs.size).toBe(50);
    expect(reqs).toEqual(resps);
  });
});
