// SPDX-License-Identifier: Apache-2.0
import { contentSha256 } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import {
  contentHash,
  cut,
  errorFields,
  finishReason,
  generateContent,
  llmRequest,
  llmResponse,
  MAX_TOOL_CALL_IDS,
  mcpCall,
  mcpResult,
  modelLabels,
  requestBody,
  StreamAssembler,
  stripPart,
  tokenCount,
  toJsonable,
  toolCallIds,
  usageTokens,
  via,
} from "../src/mapping.js";

const info = { provider: "openai.chat", model: "gpt-test", requestId: "r1", stream: false, aiVersion: "7.1.18" };

describe("helpers", () => {
  it("cut keeps whole UTF-8 characters", () => {
    expect(cut("abc", 10)).toBe("abc");
    expect(cut("éé", 3)).toBe("é");
    expect(cut("ab", 1)).toBe("a");
  });

  it("toJsonable turns call content into plain JSON", () => {
    const bytes = new Uint8Array([1, 2, 3]);
    const out = toJsonable({
      s: "x",
      n: 1.5,
      inf: Infinity,
      b: true,
      big: 10n,
      bytes,
      buf: bytes.buffer,
      url: new URL("https://example.com/a?b=1"),
      date: new Date(0),
      bad: new Date(NaN),
      fn: () => 1,
      undef: undefined,
      nested: [null, undefined, { a: 1 }],
      sym: Symbol("x"),
    });
    expect(out).toEqual({
      s: "x",
      n: "1.5",
      inf: "Infinity",
      b: true,
      big: "10",
      bytes: contentSha256(bytes),
      buf: contentSha256(bytes),
      url: "https://example.com/a?b=1",
      date: "1970-01-01T00:00:00.000Z",
      bad: null,
      nested: [null, null, { a: 1 }],
      sym: "Symbol(x)",
    });
    let deep: unknown = "end";
    for (let i = 0; i < 70; i++) deep = [deep];
    expect(contentHash(deep)).toMatch(/^[\w-]{43}$/);
    expect(JSON.stringify(toJsonable(deep))).toContain("<nested too deeply>");
    const proto = toJsonable({ ["__proto__"]: { polluted: true } }) as Record<string, unknown>;
    expect(Object.prototype.hasOwnProperty.call(proto, "__proto__")).toBe(true);
    expect(({} as Record<string, unknown>).polluted).toBeUndefined();
  });

  it("contentHash: strings as UTF-8, values as JCS, absent content as empty bytes", () => {
    expect(contentHash("hello")).toBe(contentSha256("hello"));
    expect(contentHash({ b: 1, a: 2 })).toBe(contentSha256({ a: 2, b: 1 }));
    expect(contentHash({ t: 0.1, big: 2 ** 60, l: [1, "x", null, true] })).toBe(contentSha256({ t: 0.1, big: 2 ** 60, l: [1, "x", null, true] }));
    expect(contentHash(null)).toBe(contentSha256(new Uint8Array(0)));
    expect(contentHash(undefined)).toBe(contentHash(null));
  });

  it("requestBody drops the abort signal and the per-call headers only", () => {
    const params = { prompt: [], abortSignal: new AbortController().signal, headers: { authorization: "x" }, temperature: 0 };
    expect(requestBody(params)).toEqual({ prompt: [], temperature: 0 });
    expect(requestBody(null)).toEqual({});
  });

  it("stripPart and generateContent drop provider metadata", () => {
    expect(stripPart({ type: "text", text: "a", providerMetadata: { x: 1 }, y: undefined })).toEqual({ type: "text", text: "a" });
    expect(generateContent({ content: [{ type: "text", text: "a", providerMetadata: {} }] })).toEqual([{ type: "text", text: "a" }]);
    expect(generateContent({})).toEqual([]);
  });

  it("token counts from AI SDK 5 numbers and AI SDK 6+ objects", () => {
    expect(tokenCount(5)).toBe(5);
    expect(tokenCount({ total: 7, noCache: 7 })).toBe(7);
    expect(tokenCount(undefined)).toBe(0);
    expect(tokenCount(-1)).toBe(0);
    expect(tokenCount(2.7)).toBe(2);
    expect(usageTokens({ inputTokens: 3, outputTokens: { total: 4 } })).toEqual({ tokensIn: 3, tokensOut: 4 });
    expect(usageTokens(null)).toEqual({ tokensIn: 0, tokensOut: 0 });
  });

  it("finish reasons from strings and objects; unknown values become other", () => {
    expect(finishReason("stop")).toBe("stop");
    expect(finishReason({ unified: "tool-calls", raw: "tool_calls" })).toBe("tool-calls");
    expect(finishReason("PROMPT-MARK")).toBe("other");
    expect(finishReason(undefined)).toBeUndefined();
    expect(finishReason({ unified: "" })).toBeUndefined();
  });

  it("toolCallIds lists the ids of tool-call parts, bounded", () => {
    const parts = Array.from({ length: 70 }, (_, i) => ({ type: "tool-call", toolCallId: `c${i}` }));
    expect(toolCallIds([{ type: "text", text: "x" }, { type: "tool-call", toolCallId: "a" }, { type: "tool-call" }])).toEqual(["a"]);
    expect(toolCallIds(parts)).toHaveLength(MAX_TOOL_CALL_IDS);
  });

  it("errorFields keeps the class name and status, hashes the message", () => {
    const e = Object.assign(new Error("PROMPT-MARK quoted"), { name: "AI_APICallError", statusCode: 429 });
    expect(errorFields(e)).toEqual({ error: "AI_APICallError", error_message_sha256: contentSha256("PROMPT-MARK quoted"), status_code: 429 });
    expect(errorFields(Object.assign(new Error("m"), { name: "bad name with spaces", statusCode: 42 }))).toEqual({
      error: "Error",
      error_message_sha256: contentSha256("m"),
    });
    expect(errorFields("just a string")).toEqual({ error: "Error", error_message_sha256: contentSha256("just a string") });
    expect(errorFields(undefined)).toEqual({ error: "Error" });
  });

  it("via never writes source", () => {
    expect(via("7.1.18")).toEqual({ name: "ai-sdk", version: "7.1.18" });
    expect(via(undefined)).toEqual({ name: "ai-sdk" });
  });

  it("modelLabels reads provider and modelId", () => {
    expect(modelLabels({ provider: "anthropic.messages", modelId: "claude" })).toEqual({ provider: "anthropic.messages", model: "claude" });
    expect(modelLabels(undefined)).toEqual({ provider: "unknown", model: "unknown" });
    expect(modelLabels({ provider: "p", modelId: "x".repeat(300) }).model).toHaveLength(256);
  });
});

describe("events", () => {
  it("llm.request carries the SPEC members and the hash of the call options", () => {
    const params = { prompt: [{ role: "user", content: [{ type: "text", text: "hi" }] }] };
    const e = llmRequest(info, params);
    expect(e).toEqual({
      kind: "llm.request",
      data: {
        provider: "openai.chat",
        model: "gpt-test",
        request_id: "r1",
        body_sha256: contentHash(params),
        tokens_in: 0,
        tokens_out: 0,
        stream: false,
        via: { name: "ai-sdk", version: "7.1.18" },
      },
    });
  });

  it("llm.response with every optional member", () => {
    const e = llmResponse(info, {
      content: [{ type: "tool-call", toolCallId: "c1", toolName: "t", input: "{}" }],
      usage: { inputTokens: 1, outputTokens: 2 },
      finishReason: "tool-calls",
      response: { id: "resp", modelId: "gpt-test-1" },
      durationMs: 12.6,
      aborted: true,
    });
    expect(e.data).toMatchObject({
      tokens_in: 1,
      tokens_out: 2,
      finish_reason: "tool-calls",
      response_id: "resp",
      response_model: "gpt-test-1",
      tool_call_ids: ["c1"],
      duration_ms: 13,
      aborted: true,
    });
  });

  it("llm.response for a failed call or a response too large to hash", () => {
    const failed = llmResponse(info, { content: null, error: new TypeError("x") });
    expect(failed.data).toMatchObject({ error: "TypeError", body_sha256: contentHash(null) });
    expect(failed.data.finish_reason).toBeUndefined();
    const large = llmResponse(info, { content: [{ type: "text", text: "x" }], tooLarge: true });
    expect(large.data).toMatchObject({ response_too_large: true, body_sha256: contentHash(null) });
  });

  it("mcp.call / mcp.result", () => {
    const t = { server: "ai-sdk:local", tool: "lookup", callId: "c1", aiVersion: "5.0.0" };
    expect(mcpCall(t, { q: 1 }).data).toEqual({
      server: "ai-sdk:local",
      tool: "lookup",
      call_id: "c1",
      args_sha256: contentHash({ q: 1 }),
      via: { name: "ai-sdk", version: "5.0.0" },
    });
    expect(mcpResult(t, { q: 1 }, { output: "ok", preliminary: 2, durationMs: 1 }).data).toMatchObject({
      result_sha256: contentHash("ok"),
      preliminary_results: 2,
      duration_ms: 1,
    });
    expect(mcpResult(t, {}, { error: new RangeError("r"), aborted: true }).data).toMatchObject({
      error: "RangeError",
      aborted: true,
      result_sha256: contentHash(null),
    });
  });
});

describe("StreamAssembler", () => {
  it("joins text and reasoning deltas per id, keeps whole parts, reads metadata", () => {
    const a = new StreamAssembler();
    for (const p of [
      { type: "stream-start", warnings: [] },
      { type: "response-metadata", id: "r1", modelId: "m1", timestamp: new Date() },
      { type: "reasoning-start", id: "r" },
      { type: "reasoning-delta", id: "r", delta: "think" },
      { type: "reasoning-end", id: "r" },
      { type: "text-start", id: "0" },
      { type: "text-delta", id: "0", delta: "a" },
      { type: "text-delta", id: "1", delta: "z" },
      { type: "text-delta", id: "0", textDelta: "b" },
      { type: "text-delta", id: "0" },
      { type: "text-end", id: "0" },
      { type: "tool-input-start", id: "c", toolName: "t" },
      { type: "tool-input-delta", id: "c", delta: "{}" },
      { type: "tool-input-end", id: "c" },
      { type: "tool-call", toolCallId: "c", toolName: "t", input: "{}", providerMetadata: { x: 1 } },
      { type: "file", mediaType: "image/png", data: "AAAA" },
      { type: "file", mediaType: "image/png", data: new Uint8Array(4) },
      { type: "source", sourceType: "url", id: "s", url: "https://example.com" },
      { type: "raw", rawValue: { secret: 1 } },
      { type: "ping" },
      { notype: true },
      null,
      { type: "finish", usage: { inputTokens: 1, outputTokens: 2 }, finishReason: "stop" },
    ]) {
      a.push(p);
    }
    expect(a.content).toEqual([
      { type: "reasoning", text: "think" },
      { type: "text", text: "ab" },
      { type: "text", text: "z" },
      { type: "tool-call", toolCallId: "c", toolName: "t", input: "{}" },
      { type: "file", mediaType: "image/png", data: "AAAA" },
      { type: "file", mediaType: "image/png", data: new Uint8Array(4) },
      { type: "source", sourceType: "url", id: "s", url: "https://example.com" },
    ]);
    expect(a.response).toEqual({ id: "r1", modelId: "m1" });
    expect(a.usage).toEqual({ inputTokens: 1, outputTokens: 2 });
    expect(a.finishReason).toBe("stop");
    expect(a.streamError).toBeUndefined();
    expect(a.tooLarge).toBe(false);
  });

  it("records an error part", () => {
    const a = new StreamAssembler();
    a.push({ type: "error", error: new Error("x") });
    expect(a.streamError).toBeInstanceOf(Error);
    const b = new StreamAssembler();
    b.push({ type: "error" });
    expect(b.streamError).toBe("stream error");
  });

  it("stops keeping content past its limit", () => {
    const a = new StreamAssembler(5);
    a.push({ type: "text-start", id: "0" });
    a.push({ type: "text-delta", id: "0", delta: "1234" });
    a.push({ type: "text-delta", id: "0", delta: "5678" });
    a.push({ type: "text-delta", id: "0", delta: "9" });
    a.push({ type: "text-start", id: "1" });
    a.push({ type: "tool-call", toolCallId: "c" });
    expect(a.tooLarge).toBe(true);
    expect(a.content).toEqual([]);
  });
});
