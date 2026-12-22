// SPDX-License-Identifier: Apache-2.0
import { contentSha256 } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import {
  apiHost,
  buildEvents,
  contentHash,
  errorFields,
  LOCAL_SERVER,
  type MastraSpan,
  PROVIDER_SERVER,
  toJsonable,
  toolName,
} from "../src/index.js";
import { cut, specTime } from "../src/mapping.js";
import { capture, ended } from "./helpers.js";

const EMPTY_SHA = contentSha256(new Uint8Array(0));

function span(over: Partial<MastraSpan>): MastraSpan {
  return {
    id: "a1b2c3d4e5f60718",
    traceId: "0123456789abcdef0123456789abcdef",
    type: "tool_call",
    startTime: new Date("2026-12-22T10:00:00.123Z"),
    endTime: "2026-12-22T10:00:01.5Z",
    ...over,
  };
}

describe("buildEvents on recorded spans", () => {
  const modern = capture("1.91.0").scenarios;

  it("hashes the inference input and output exactly", () => {
    const inference = ended(modern.generate!, "model_inference")[1];
    const [request, response] = buildEvents(inference, { mastraVersion: "1.91.0" });
    expect(request!.kind).toBe("llm.request");
    expect(request!.data.body_sha256).toBe(contentSha256(inference.input));
    expect(response!.data.body_sha256).toBe(contentSha256(inference.output));
    expect(request!.data).toMatchObject({ api: "mastra", provider: "openai", model: "gpt-test", step_index: 1, tokens_in: 11, tokens_out: 0 });
    expect(response!.data).toMatchObject({ response_id: "chatcmpl-2", tokens_out: 3, finish_reason: "stop", request_id: inference.id });
    expect(request!.data.response_model).toBeUndefined();
  });

  it("hashes tool arguments and results", () => {
    const tool = ended(modern.generate!, "tool_call")[0];
    const [call, result] = buildEvents(tool);
    expect(call!.data.args_sha256).toBe(contentSha256(tool.input));
    expect(result!.data.result_sha256).toBe(contentSha256(tool.output));
    expect(call!.data).toMatchObject({ server: LOCAL_SERVER, tool: "lookup", call_id: tool.id, parent_span_id: tool.parentSpanId });
  });

  it("returns nothing for spans that are not calls", () => {
    for (const type of ["agent_run", "model_generation", "workflow_run", "workflow_step", "generic"]) {
      for (const s of ended(modern.workflow!, type)) expect(buildEvents(s)).toEqual([]);
    }
  });
});

describe("buildEvents edge cases", () => {
  it("falls back to the generation's model and provider", () => {
    const [request] = buildEvents(span({ type: "model_step", input: "x", output: "y" }), { model: "m1", provider: "p1", streaming: false });
    expect(request!.data).toMatchObject({ model: "m1", provider: "p1", streaming: false });
    const [unknown] = buildEvents(span({ type: "model_step" }));
    expect(unknown!.data).toMatchObject({ model: "unknown", provider: "unknown" });
  });

  it("records the endpoint host and a different response model", () => {
    const [req] = buildEvents(
      span({
        type: "model_inference",
        attributes: { model: "gpt-x", responseModel: "gpt-x-2026", serverAddress: "api.example.com", serverPort: 8443, finishReason: "has spaces" },
        input: [],
        output: {},
      }),
    );
    expect(req!.data).toMatchObject({ api_host: "api.example.com:8443", response_model: "gpt-x-2026" });
    expect(req!.data.finish_reason).toBeUndefined();
  });

  it("marks withheld and missing content", () => {
    const [req, res] = buildEvents(span({ type: "model_inference" }));
    expect(req!.data.content_withheld).toBe(true);
    expect(res!.data.content_withheld).toBe(true);
    expect(req!.data.body_sha256).toBe(EMPTY_SHA);
    const [, missing] = buildEvents(span({ type: "model_inference", input: "prompt" }));
    expect(missing!.data.response_missing).toBe(true);
    const [, toolMissing] = buildEvents(span({ input: { a: 1 } }));
    expect(toolMissing!.data.result_missing).toBe(true);
    const [hiddenCall, hiddenResult] = buildEvents(span({ output: "r" }));
    expect(hiddenCall!.data.content_withheld).toBe(true);
    expect(hiddenResult!.data.result_missing).toBeUndefined();
  });

  it("hashes empty bytes for the response of a failed call", () => {
    const [, res] = buildEvents(
      span({ type: "model_inference", input: "p", output: { text: "partial" }, attributes: { usage: { inputTokens: 5, outputTokens: 2 } }, errorInfo: { message: "secret prompt echoed", name: "AI_APICallError" } }),
    );
    expect(res!.data).toMatchObject({ body_sha256: EMPTY_SHA, tokens_in: 5, tokens_out: 0, error: "AI_APICallError" });
    expect(JSON.stringify(res)).not.toContain("secret");
  });

  it("names MCP and provider tools", () => {
    const [mcp] = buildEvents(span({ type: "mcp_tool_call", entityType: "tool", entityName: "fs_read_file", attributes: { mcpServer: "fs", serverVersion: "2.0.0", toolCallId: "call_9" } }));
    expect(mcp!.data).toMatchObject({ server: "fs", tool: "read_file", server_version: "2.0.0", tool_call_id: "call_9" });
    const [provider] = buildEvents(span({ type: "provider_tool_call", name: "provider_tool: 'web_search'" }));
    expect(provider!.data).toMatchObject({ server: PROVIDER_SERVER, tool: "web_search" });
    const [anon] = buildEvents(span({ type: "mcp_tool_call", attributes: {} }));
    expect(anon!.data).toMatchObject({ server: LOCAL_SERVER, tool: "unknown" });
  });
});

describe("helpers", () => {
  it("toolName", () => {
    expect(toolName(span({ entityType: "tool", entityName: "lookup" }))).toBe("lookup");
    expect(toolName(span({ entityType: "workflow_step", entityName: "Agent", name: "tool: 'calc'" }))).toBe("calc");
    expect(toolName(span({ entityType: "workflow_step", entityName: "Agent", name: "no quotes" }))).toBe("Agent");
    expect(toolName(span({ entityType: "tool", entityName: "notes_" }), "notes")).toBe("notes_");
  });

  it("errorFields keeps identifiers only", () => {
    expect(errorFields(span({}))).toEqual({});
    expect(errorFields(span({ attributes: { success: false } }))).toEqual({ error: "error" });
    expect(errorFields(span({ attributes: { finishReason: "error" } }))).toEqual({ error: "error" });
    expect(
      errorFields(span({ errorInfo: { message: "carol's salary", name: "Error with spaces", id: "TOOL_EXECUTION_FAILED", domain: "TOOL", category: "USER carol" } })),
    ).toEqual({ error: "error", error_id: "TOOL_EXECUTION_FAILED", error_domain: "TOOL" });
  });

  it("apiHost", () => {
    expect(apiHost("api.openai.com", undefined)).toBe("api.openai.com");
    expect(apiHost("h", 0)).toBe("h");
    expect(apiHost("https://user:pw@h/path", 1)).toBeUndefined();
    expect(apiHost(undefined, 1)).toBeUndefined();
  });

  it("specTime", () => {
    expect(specTime(new Date("2026-01-02T03:04:05.678Z"))).toBe("2026-01-02T03:04:05.678000000Z");
    expect(specTime("2026-01-02T03:04:05+02:00")).toBe("2026-01-02T01:04:05.000000000Z");
    expect(specTime("2026-01-02T03:04:05.123456789Z")).toBe("2026-01-02T03:04:05.123456789Z");
    expect(specTime(new Date(Number.NaN))).toBeUndefined();
    expect(specTime("yesterday")).toBeUndefined();
    expect(specTime("2026-13-45T03:04:05Z")).toBeUndefined();
    expect(specTime(42)).toBeUndefined();
  });

  it("toJsonable and contentHash", () => {
    const bytes = new Uint8Array([1, 2]);
    class Box {
      v = 1;
      fn = (): number => 1;
    }
    const deep: any = {};
    let cur = deep;
    for (let i = 0; i < 60; i++) cur = cur.x = {};
    expect(
      toJsonable({ d: new Date("2026-01-01T00:00:00Z"), bad: new Date(Number.NaN), b: bytes, u: new URL("https://e.example/a"), n: Number.NaN, i: 10n, s: Symbol("s"), box: new Box(), skip: undefined, arr: [null, undefined, true] }),
    ).toEqual({ d: "2026-01-01T00:00:00.000Z", bad: null, b: contentSha256(bytes), u: "https://e.example/a", n: "NaN", i: "10", s: "Symbol(s)", box: { v: 1 }, arr: [null, null, true] });
    expect(JSON.stringify(toJsonable(deep))).toContain("<nested too deeply>");
    expect(toJsonable(() => 1)).toBe("[function]");
    expect(contentHash(undefined)).toBe(EMPTY_SHA);
    expect(contentHash("abc")).toBe(contentSha256("abc"));
    expect(contentHash({ a: 1 })).toBe(contentSha256({ a: 1 }));
  });

  it("cut never splits a character", () => {
    expect(cut("abc", 10)).toBe("abc");
    expect(cut("éé", 3)).toBe("é");
  });
});
