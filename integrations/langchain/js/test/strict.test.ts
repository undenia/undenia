// SPDX-License-Identifier: Apache-2.0
// Strict mode: each model and tool call is declared with Client.sendNow() before it starts,
// and is not made when Undenia does not accept the declaration.
import { AIMessage, HumanMessage } from "@langchain/core/messages";
import { tool } from "@langchain/core/tools";
import { FakeListChatModel } from "@langchain/core/utils/testing";
import { END, MessagesAnnotation, START, StateGraph } from "@langchain/langgraph";
import { ToolNode, toolsCondition } from "@langchain/langgraph/prebuilt";
import { Client, type Transport, TransportError } from "@undenia/sdk";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { z } from "zod";

import { handlerFromEnv, UndeniaCallbackHandler, UndeniaUnavailableError } from "../src/index.js";
import { eventsOf, MemoryTransport, ScriptedChatModel } from "./helpers.js";

const PROMPT = "summarise the payroll file for alice";

/** Accepts, refuses or hangs, as told. */
class SwitchTransport extends MemoryTransport {
  mode: "accept" | "refuse" | "hang" = "accept";
  override send(batch: Uint8Array[], options?: { signal?: AbortSignal }): Promise<void> {
    if (this.mode === "refuse") return Promise.reject(new TransportError("unix socket: ECONNREFUSED", true));
    if (this.mode === "hang") {
      return new Promise((_, reject) => {
        options?.signal?.addEventListener("abort", () => {
          reject(new TransportError("unix socket: aborted", true));
        });
      });
    }
    return super.send(batch);
  }
}

function strictHandler(transport: Transport, extra: Partial<ConstructorParameters<typeof UndeniaCallbackHandler>[0]> = {}) {
  const errors: string[] = [];
  const handler = new UndeniaCallbackHandler({
    defaultAgentId: "tests",
    strict: true,
    strictTimeoutMs: 200,
    clientFactory: (agentId, agentName) => new Client({ agentId, agentName, transport, flushIntervalMs: 5, maxRetries: 0 }),
    onError: (m) => errors.push(m),
    ...extra,
  });
  return { handler, errors };
}

let ran = 0;
const lookupSalary = tool(
  async ({ employee }: { employee: string }) => {
    ran++;
    return `${employee}: ZQXSALARY`;
  },
  { name: "lookup_salary", description: "Look up the salary of an employee.", schema: z.object({ employee: z.string() }) },
);

beforeEach(() => {
  ran = 0;
  // LangChain logs a handler error it re-raises.
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("strict mode", () => {
  it("declares start events before the call when Undenia accepts them", async () => {
    const transport = new SwitchTransport();
    const { handler } = strictHandler(transport);
    expect(handler.raiseError).toBe(true);
    const model = new ScriptedChatModel([
      new AIMessage({ content: "", tool_calls: [{ name: "lookup_salary", args: { employee: "alice" }, id: "call_1", type: "tool_call" }] }),
      new AIMessage("done"),
    ]);
    const graph = new StateGraph(MessagesAnnotation)
      .addNode("agent", async (state) => ({ messages: [await model.invoke(state.messages)] }))
      .addNode("tools", new ToolNode([lookupSalary]))
      .addEdge(START, "agent")
      .addConditionalEdges("agent", toolsCondition)
      .addEdge("tools", "agent")
      .compile({ name: "payroll" });
    const out = await graph.invoke({ messages: [new HumanMessage(PROMPT)] }, { callbacks: [handler] });
    expect(out.messages.at(-1)!.content).toBe("done");
    expect(ran).toBe(1);
    const events = await eventsOf(handler, transport);
    // Start events are sent at once, end events through the queue: compare per kind.
    const byKind = (kind: string) => events.filter((e) => e.kind === kind).map((e) => e.data.declared_before_call);
    expect(byKind("llm.request")).toEqual([true, true]);
    expect(byKind("mcp.call")).toEqual([true]);
    expect(byKind("llm.response")).toEqual([undefined, undefined]);
    expect(byKind("mcp.result")).toEqual([undefined]);
    expect(events.every((e) => e.agent.id === "payroll")).toBe(true);
    expect(transport.wire).not.toContain("alice");
    expect(handler.stats).toMatchObject({ strictDeclared: 3, strictRefused: 0, llmCalls: 2, toolCalls: 1, errors: 0 });
    await handler.close();
  });

  it("refuses the model call when Undenia is down", async () => {
    const transport = new SwitchTransport();
    transport.mode = "refuse";
    const { handler, errors } = strictHandler(transport);
    const model = new ScriptedChatModel([new AIMessage("never")]);
    const generate = vi.spyOn(model, "_generate");
    await expect(model.invoke(PROMPT, { callbacks: [handler] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    expect(generate).not.toHaveBeenCalled();
    expect(handler.stats).toMatchObject({ strictRefused: 1, strictDeclared: 0, llmCalls: 0, droppedAfterRetries: 1 });
    expect(errors.some((m) => m.includes("TransportError"))).toBe(true);
    // Its end is never declared.
    transport.mode = "accept";
    expect(await eventsOf(handler, transport)).toEqual([]);
  });

  it("refuses the tool call when Undenia is down: the tool never runs", async () => {
    const transport = new SwitchTransport();
    transport.mode = "refuse";
    const { handler } = strictHandler(transport);
    await expect(lookupSalary.invoke({ employee: "alice" }, { callbacks: [handler] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    expect(ran).toBe(0);
    expect(handler.stats).toMatchObject({ strictRefused: 1, toolCalls: 0 });
  });

  it("refuses within the timeout when Undenia does not answer", async () => {
    const transport = new SwitchTransport();
    transport.mode = "hang";
    const { handler } = strictHandler(transport, { strictTimeoutMs: 50 });
    const started = performance.now();
    await expect(lookupSalary.invoke({ employee: "alice" }, { callbacks: [handler] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    expect(performance.now() - started).toBeLessThan(1000);
    expect(ran).toBe(0);
  });

  it("stops a LangGraph.js graph at the refused call", async () => {
    const transport = new SwitchTransport();
    const { handler } = strictHandler(transport);
    const model = new ScriptedChatModel([
      new AIMessage({ content: "", tool_calls: [{ name: "lookup_salary", args: { employee: "alice" }, id: "call_1", type: "tool_call" }] }),
    ]);
    const graph = new StateGraph(MessagesAnnotation)
      .addNode("agent", async (state) => {
        const reply = await model.invoke(state.messages);
        transport.mode = "refuse"; // Undenia goes down after the model call
        return { messages: [reply] };
      })
      .addNode("tools", new ToolNode([lookupSalary], { handleToolErrors: false }))
      .addEdge(START, "agent")
      .addConditionalEdges("agent", toolsCondition)
      .addEdge("tools", END)
      .compile();
    await expect(graph.invoke({ messages: [new HumanMessage(PROMPT)] }, { callbacks: [handler] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    expect(ran).toBe(0);
  });

  it("refuses the call when the connector itself fails", async () => {
    const transport = new SwitchTransport();
    const { handler, errors } = strictHandler(transport, {
      clientFactory: () => {
        throw new Error("broken factory");
      },
    });
    await expect(lookupSalary.invoke({ employee: "alice" }, { callbacks: [handler] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    await expect(new FakeListChatModel({ responses: ["x"] }).invoke(PROMPT, { callbacks: [handler] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    expect(handler.stats).toMatchObject({ strictRefused: 2, errors: 2 });
    expect(errors).toEqual(["@undenia/langchain: Error", "@undenia/langchain: Error"]);
  });

  it("chains connector_dropped on a strict declaration after a loss", async () => {
    const transport = new SwitchTransport();
    const { handler } = strictHandler(transport);
    transport.mode = "refuse";
    await expect(lookupSalary.invoke({ employee: "a" }, { callbacks: [handler] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    transport.mode = "accept";
    await lookupSalary.invoke({ employee: "b" }, { callbacks: [handler] });
    const [call] = await eventsOf(handler, transport);
    expect(call!.data).toMatchObject({ declared_before_call: true, connector_dropped: 1 });
    expect(new UndeniaUnavailableError().message).toContain("strict mode");
  });

  it("is off by default, and can be turned on from the environment", async () => {
    const off = new UndeniaCallbackHandler({ endpoint: "unix:///nonexistent/undenia.sock" });
    expect(off.raiseError).toBe(false);
    await expect(lookupSalary.invoke({ employee: "x" }, { callbacks: [off] })).resolves.toContain("ZQXSALARY");
    await off.close(100);
    const on = handlerFromEnv({ UNDENIA_ENDPOINT: "unix:///nonexistent/undenia.sock", UNDENIA_LANGCHAIN_STRICT: " TRUE " });
    expect(on.raiseError).toBe(true);
    await expect(lookupSalary.invoke({ employee: "x" }, { callbacks: [on] })).rejects.toBeInstanceOf(UndeniaUnavailableError);
    expect(handlerFromEnv({ UNDENIA_LANGCHAIN_STRICT: "no" }).raiseError).toBe(false);
    expect(() => new UndeniaCallbackHandler({ strict: true, strictTimeoutMs: 0 })).toThrow(RangeError);
  });
});
