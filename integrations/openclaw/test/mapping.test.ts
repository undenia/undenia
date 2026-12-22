// SPDX-License-Identifier: Apache-2.0
import { contentSha256 } from "@undenia/sdk/node";
import { describe, expect, it } from "vitest";

import {
  blockedResult,
  cut,
  hashValue,
  llmRequest,
  llmResponse,
  mcpServerNames,
  resolveAgent,
  splitTool,
  toHashable,
  toolCall,
  toolResult,
} from "../src/mapping.js";

const via = { name: "openclaw" as const };
const EMPTY = contentSha256(new Uint8Array(0));

describe("cut", () => {
  it("keeps short strings and cuts on a character boundary", () => {
    expect(cut("abc", 10)).toBe("abc");
    expect(cut("ééé", 3)).toBe("é");
    expect(cut("a😀b", 4)).toBe("a");
  });
});

describe("toHashable", () => {
  it("is like JSON for plain data", () => {
    expect(toHashable({ a: 1, b: [true, null, "x"], c: undefined, d: () => 1 })).toEqual({ a: 1, b: [true, null, "x"] });
    expect(toHashable([undefined, Symbol("s")])).toEqual([null, null]);
    expect(toHashable(Number.NaN)).toBeNull();
    expect(toHashable(Infinity)).toBeNull();
    expect(toHashable(10n)).toBe(10n);
    expect(toHashable(undefined)).toBeUndefined();
  });

  it("handles dates, maps, sets, bytes and class instances", () => {
    expect(toHashable(new Date(0))).toBe("1970-01-01T00:00:00.000Z");
    expect(toHashable(new Date(Number.NaN))).toBeNull();
    expect(toHashable(new Map([["k", 1]]))).toEqual([["k", 1]]);
    expect(toHashable(new Set([1, 2]))).toEqual([1, 2]);
    const bytes = new Uint8Array([1, 2]);
    expect(toHashable(bytes)).toBe(bytes);
    expect(toHashable(new Uint16Array([1]).buffer)).toEqual(new Uint8Array([1, 0]));
    expect(toHashable(new DataView(new Uint8Array([7]).buffer))).toEqual(new Uint8Array([7]));
    class Point {
      constructor(
        public x: number,
        public y: number,
      ) {}
    }
    expect(toHashable(new Point(1, 2))).toEqual({ x: 1, y: 2 });
  });

  it("uses toJSON, and survives a throwing one", () => {
    expect(toHashable({ toJSON: () => ({ v: 1 }) })).toEqual({ v: 1 });
    const bad = { toJSON: () => { throw new Error("no"); } };
    expect(toHashable(bad)).toBe("[object Object]");
    const self = { toJSON(): unknown { return self; }, a: 1 };
    expect(toHashable(self)).toEqual({ a: 1 });
  });

  it("marks cycles, deep nesting and unreadable members instead of failing", () => {
    const a: Record<string, unknown> = { n: 1 };
    a.self = a;
    expect(toHashable(a)).toEqual({ n: 1, self: "[circular]" });
    let deep: unknown = "leaf";
    for (let i = 0; i < 100; i++) deep = [deep];
    expect(JSON.stringify(toHashable(deep))).toContain("[nested]");
    expect(() => hashValue(deep)).not.toThrow();
    const getter = Object.defineProperty({}, "boom", { enumerable: true, get: () => { throw new Error("x"); } });
    expect(toHashable(getter)).toEqual({ boom: "[unreadable]" });
    const shared = { s: 1 };
    expect(toHashable([shared, shared])).toEqual([{ s: 1 }, { s: 1 }]);
  });

  it("keeps __proto__ as a plain member", () => {
    const v = JSON.parse('{"__proto__": {"x": 1}}');
    expect(Object.keys(toHashable(v) as object)).toEqual(["__proto__"]);
  });
});

describe("hashValue", () => {
  it("hashes undefined as empty bytes and strings as UTF-8", () => {
    expect(hashValue(undefined)).toBe(EMPTY);
    expect(hashValue("abc")).toBe(contentSha256("abc"));
    expect(hashValue({ b: 1, a: 2 })).toBe(hashValue({ a: 2, b: 1 }));
  });
});

describe("resolveAgent", () => {
  it("prefers the configured id, then the agent id, then the session id", () => {
    expect(resolveAgent({ agentId: "main", sessionId: "s" }, "e", "fixed")).toEqual({ id: "fixed", name: "fixed" });
    expect(resolveAgent({ agentId: " main ", sessionId: "s" }, "e")).toEqual({ id: "main", name: "main" });
    expect(resolveAgent({ sessionId: "s" }, "e")).toEqual({ id: "s", name: "s" });
    expect(resolveAgent({}, "e")).toEqual({ id: "e", name: "e" });
    expect(resolveAgent(undefined, undefined)).toEqual({ id: "openclaw", name: "openclaw" });
    expect(resolveAgent({ agentId: 42 }, "")).toEqual({ id: "openclaw", name: "openclaw" });
    expect(Buffer.byteLength(resolveAgent({ agentId: "é".repeat(300) }, undefined).id)).toBeLessThanOrEqual(256);
  });
});

describe("splitTool and mcpServerNames", () => {
  const servers = mcpServerNames({ mcp: { servers: { github: {}, fs: {} } } });
  it("reads configured MCP servers", () => {
    expect([...servers].sort()).toEqual(["fs", "github"]);
    expect(mcpServerNames(undefined).size).toBe(0);
    expect(mcpServerNames({ mcp: [] }).size).toBe(0);
  });
  it("splits <server>__<tool> for configured servers only", () => {
    expect(splitTool("github__create_issue", servers)).toEqual({ server: "github", tool: "create_issue" });
    expect(splitTool("other__thing", servers)).toEqual({ server: "openclaw:local", tool: "other__thing" });
    expect(splitTool("exec", servers)).toEqual({ server: "openclaw:local", tool: "exec" });
    expect(splitTool("github__", servers)).toEqual({ server: "openclaw:local", tool: "github__" });
    expect(splitTool("__x", servers)).toEqual({ server: "openclaw:local", tool: "__x" });
    expect(splitTool(undefined, servers)).toEqual({ server: "openclaw:local", tool: "unknown" });
  });
});

describe("event builders", () => {
  it("llm.request falls back to the context and to unknown", () => {
    const e = llmRequest({}, { modelProviderId: "p", modelId: "m" }, { name: "openclaw", version: "v" }, "r");
    expect(e.data).toMatchObject({ provider: "p", model: "m", request_id: "r", via: { name: "openclaw", version: "v" } });
    expect(e.data).not.toHaveProperty("run_id");
    expect(e.data).not.toHaveProperty("images");
    expect(llmRequest({}, undefined, via, "r").data).toMatchObject({ provider: "unknown", model: "unknown" });
    expect(llmRequest({ imagesCount: 2, tools: [] }, undefined, via, "r").data).toMatchObject({ images: 2, tools_offered: 0 });
  });

  it("llm.response reads usage from the event, else from the last message", () => {
    const e = llmResponse({ lastAssistant: { provider: "lp", model: "lm", usage: { input: 3, output: 4, cacheRead: 5, cacheWrite: 6 } } }, undefined, via, "r");
    expect(e.data).toMatchObject({ provider: "lp", model: "lm", tokens_in: 3, tokens_out: 4, tokens_cache_read: 5, tokens_cache_write: 6 });
    const f = llmResponse({ usage: { input: 1, output: 2 }, lastAssistant: { usage: { input: 9 } } }, { modelProviderId: "cp", modelId: "cm" }, via, "r");
    expect(f.data).toMatchObject({ provider: "cp", model: "cm", tokens_in: 1, tokens_out: 2 });
    expect(llmResponse({}, undefined, via, "r").data).toMatchObject({ provider: "unknown", tokens_in: 0, tokens_out: 0 });
    expect(llmResponse({ usage: { input: -1, output: Number.NaN } }, undefined, via, "r").data).toMatchObject({ tokens_in: 0, tokens_out: 0 });
  });

  it("llm.response errors keep only a type and a short code", () => {
    const e = llmResponse({ lastAssistant: { stopReason: "error", errorCode: 429, errorMessage: "SECRET quota for alice", errorBody: "SECRET" }, usage: { output: 5 } }, undefined, via, "r");
    expect(e.data).toMatchObject({ error: "model_error", error_code: "429", tokens_out: 0, stop_reason: "error" });
    expect(JSON.stringify(e.data)).not.toContain("SECRET");
    const typed = llmResponse({ lastAssistant: { errorType: "rate_limit", errorCode: "x".repeat(50) } }, undefined, via, "r");
    expect(typed.data.error).toBe("rate_limit");
    expect(typed.data.error_code).toHaveLength(32);
    expect(llmResponse({ lastAssistant: { errorCode: {} } }, undefined, via, "r").data).not.toHaveProperty("error_code");
  });

  it("mcp.call and mcp.result", () => {
    const servers = new Set(["github"]);
    const call = toolCall({ toolName: "github__search", params: { q: "x" }, toolKind: "code_mode_exec" }, { runId: "r", sessionId: "s", trigger: "cron" }, via, servers, "c1");
    expect(call.data).toMatchObject({ server: "github", tool: "search", call_id: "c1", run_id: "r", session_id: "s", trigger: "cron", tool_kind: "code_mode_exec", args_sha256: contentSha256({ q: "x" }) });
    const noParams = toolCall({ toolName: "exec" }, undefined, via, servers, "c2");
    expect(noParams.data.args_sha256).toBe(contentSha256({}));
    const res = toolResult({ toolName: "exec", params: { cmd: "ls" }, error: "SECRET failed", durationMs: 12.7 }, { toolName: "exec" }, via, servers, "c2");
    expect(res.data).toMatchObject({ result_missing: true, result_sha256: EMPTY, error: "tool_error", duration_ms: 12 });
    expect(JSON.stringify(res.data)).not.toContain("SECRET");
    const fromCtx = toolResult({ result: "ok" }, { toolName: "read" }, via, servers, "c3");
    expect(fromCtx.data).toMatchObject({ tool: "read", result_sha256: contentSha256("ok") });
    expect(fromCtx.data).not.toHaveProperty("result_missing");
    const blocked = blockedResult({ toolName: "exec", params: { a: 1 } }, undefined, via, servers, "c4");
    expect(blocked.data).toMatchObject({ error: "blocked_by_undenia_strict_mode", result_missing: true, args_sha256: contentSha256({ a: 1 }) });
  });
});
