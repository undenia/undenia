// SPDX-License-Identifier: Apache-2.0
// The mapping on the callback payloads recorded from the Python LangChain
// (../tests/fixtures): the same payloads hash to the same values in both
// languages (parity.json is written by the Python mapping).
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { AIMessage, HumanMessage, ToolMessage } from "@langchain/core/messages";
import { contentSha256 } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import {
  cut,
  errorName,
  hashValue,
  llmModel,
  llmProvider,
  messageView,
  requestBody,
  resolveAgent,
  responseBody,
  responseId,
  runExtra,
  tokenUsage,
  toJsonable,
  toolArgs,
  toolName,
  toolServer,
} from "../src/mapping.js";

const FIXTURES = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "tests", "fixtures");
const parity = JSON.parse(readFileSync(join(FIXTURES, "parity.json"), "utf8")) as Record<string, Record<string, string>>;
const EMPTY = contentSha256(new Uint8Array(0));

describe("parity with the Python package", () => {
  const names = readdirSync(FIXTURES)
    .filter((f) => f.endsWith(".json") && f !== "parity.json")
    .map((f) => f.slice(0, -5));
  it("has vectors for every fixture", () => {
    expect(Object.keys(parity).sort()).toEqual(names.sort());
  });
  for (const name of names) {
    it(name, () => {
      const calls = JSON.parse(readFileSync(join(FIXTURES, `${name}.json`), "utf8")) as Record<string, any>[];
      const got: Record<string, string> = {};
      for (const call of calls) {
        if (call.hook === "on_chat_model_start") got.request = hashValue(requestBody(call.messages));
        else if (call.hook === "on_llm_start") got.request = hashValue(requestBody(undefined, call.prompts));
        else if (call.hook === "on_llm_end") got.response = hashValue(responseBody(call.response));
        else if (call.hook === "on_tool_start") got.args = hashValue(toolArgs(JSON.stringify(call.inputs ?? call.input_str)));
        else if (call.hook === "on_tool_end") {
          const out = call.output;
          got.result = hashValue(out && typeof out === "object" && out.type === "tool" ? new ToolMessage(out) : out);
        }
      }
      expect(got).toEqual(parity[name]);
    });
  }
});

describe("pure functions", () => {
  it("views messages like the Python package", () => {
    expect(messageView(new HumanMessage("hi"))).toEqual({ type: "human", content: "hi" });
    expect(messageView(new AIMessage({ content: "", name: "bot", tool_calls: [{ name: "t", args: { a: 1 }, id: "c1", type: "tool_call" }] }))).toEqual({
      type: "ai",
      content: "",
      name: "bot",
      tool_calls: [{ name: "t", args: { a: 1 }, id: "c1" }],
    });
    expect(messageView({ type: "AIMessageChunk", content: "x" })).toEqual({ type: "ai", content: "x" });
    expect(messageView({ type: "tool", content: "r", tool_call_id: "c" })).toEqual({ type: "tool", content: "r", tool_call_id: "c" });
    expect(messageView(null)).toEqual({ type: "unknown", content: null });
    expect(messageView({ type: "ai", content: "", tool_calls: [{}] })).toEqual({ type: "ai", content: "", tool_calls: [{ name: null, args: null, id: null }] });
  });

  it("builds request and response bodies", () => {
    const a = [{ type: "human", content: "a" }];
    expect(requestBody([a])).toEqual(a);
    expect(requestBody([a, a])).toEqual([a, a]);
    expect(requestBody(["x"])).toEqual("x");
    expect(requestBody(undefined, ["p"])).toBe("p");
    expect(requestBody(undefined, ["p", "q"])).toEqual(["p", "q"]);
    expect(requestBody()).toBeNull();
    const gen = { text: "x", message: { type: "ai", content: "x", id: "chatcmpl-1", usage_metadata: { input_tokens: 3, output_tokens: 2 } } };
    const res = { generations: [[gen, { text: "y" }]] };
    expect(responseBody(res)).toEqual([{ type: "ai", content: "x" }, "y"]);
    expect(responseBody({ generations: [[]] })).toBeNull();
    expect(responseBody({})).toBeNull();
    expect(tokenUsage(res)).toEqual([3, 2]);
    expect(responseId(res)).toBe("chatcmpl-1");
    expect(responseId({ generations: [[{ message: { id: "run-1" } }]] })).toBeUndefined();
    expect(tokenUsage({ generations: [], llmOutput: { tokenUsage: { promptTokens: 7, completionTokens: 1 } } })).toEqual([7, 1]);
    expect(tokenUsage({ generations: [], llmOutput: { usage: { input_tokens: 5, output_tokens: 6.7 } } })).toEqual([5, 6]);
    expect(tokenUsage({ generations: [], llmOutput: { usage: { input_tokens: Number.NaN } } })).toEqual([0, 0]);
    expect(tokenUsage({})).toEqual([0, 0]);
  });

  it("names providers, models, tools and servers", () => {
    expect(llmProvider({ ls_provider: "openai" }, {})).toBe("openai");
    expect(llmProvider({}, { id: ["x", "ChatThing"] })).toBe("ChatThing");
    expect(llmProvider({}, {})).toBe("unknown");
    expect(llmModel({ ls_model_name: "gpt-x" }, {}, {})).toBe("gpt-x");
    expect(llmModel({}, { modelName: "m2" }, {})).toBe("m2");
    expect(llmModel({}, {}, { id: ["A"] })).toBe("A");
    expect(llmModel({}, {}, null)).toBe("unknown");
    expect(toolName({}, "lookup")).toBe("lookup");
    expect(toolName({ name: "n" }, undefined)).toBe("n");
    expect(toolName(null, undefined)).toBe("unknown");
    expect(toolServer({ undenia_mcp_server: "fs" })).toBe("fs");
    expect(toolServer({})).toBe("langchain:local");
    expect(toolArgs('{"a":1}')).toEqual({ a: 1 });
    expect(toolArgs("{not json")).toBe("{not json");
    expect(toolArgs("[1]")).toBe("[1]");
    expect(toolArgs("plain")).toBe("plain");
    class BoomError extends Error {}
    expect(errorName(new BoomError("secret"))).toBe("BoomError");
    expect(errorName("x")).toBe("Error");
  });

  it("resolves the agent", () => {
    const ctx = { graph: "supervisor", node: "research" };
    expect(resolveAgent({ undenia_agent_id: "billing", undenia_agent_name: "Billing" }, ctx, "r")).toEqual(["billing", "Billing"]);
    expect(resolveAgent({}, ctx, "r")).toEqual(["supervisor", "supervisor"]);
    expect(resolveAgent({}, { graph: "LangGraph" }, "r")).toEqual(["r", "r"]);
    expect(resolveAgent({}, {}, undefined)).toEqual(["langchain", "langchain"]);
    expect(resolveAgent({}, ctx, undefined, ["node"])).toEqual(["research", "research"]);
    expect(resolveAgent({ langgraph_node: "n" }, {}, undefined, ["node"])).toEqual(["n", "n"]);
    expect(new TextEncoder().encode(resolveAgent({ undenia_agent_id: "é".repeat(300) }, {}, undefined)[0]).length).toBeLessThanOrEqual(256);
  });

  it("adds run context", () => {
    const extra = runExtra({ langgraph_node: "n", langgraph_step: 3, thread_id: "user@example.com" }, { graph: "g" }, "p-1", "1.2.3");
    expect(extra).toEqual({
      parent_id: "p-1",
      langgraph_graph: "g",
      langgraph_node: "n",
      langgraph_step: 3,
      thread_sha256: contentSha256("user@example.com"),
      via: { name: "langchain", version: "1.2.3" },
    });
    expect(runExtra({ thread_id: 7 }, {}, undefined, undefined)).toEqual({ thread_sha256: contentSha256("7"), via: { name: "langchain" } });
  });

  it("makes values hashable", () => {
    class WithJson {
      toJSON(): unknown {
        return { a: 1 };
      }
    }
    class BadJson {
      toJSON(): unknown {
        throw new Error("no");
      }
    }
    class Plain {
      x = 1;
    }
    expect(toJsonable(new WithJson())).toEqual({ a: 1 });
    expect(toJsonable(new BadJson())).toBe("[object Object]");
    expect(toJsonable(new Plain())).toEqual({ x: 1 });
    expect(toJsonable({ a: undefined, f: () => 1, b: 2 })).toEqual({ b: 2 });
    expect(toJsonable(new Uint8Array([0]))).toBe(contentSha256(new Uint8Array([0])));
    expect(toJsonable(10n)).toBe("10");
    expect(toJsonable(Number.POSITIVE_INFINITY)).toBe("Infinity");
    expect(toJsonable(Symbol.for("s"))).toBe("Symbol(s)");
    let deep: unknown = "x";
    for (let i = 0; i < 40; i++) deep = [deep];
    expect(JSON.stringify(toJsonable(deep))).toContain("<nested too deeply>");
    expect(hashValue(undefined)).toBe(EMPTY);
    expect(cut("abc", 2)).toBe("ab");
    expect(cut("é", 1)).toBe("");
  });
});
