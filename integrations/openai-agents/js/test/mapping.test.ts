// SPDX-License-Identifier: Apache-2.0
import { contentSha256, sanitizeData } from "@undenia/sdk";
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { apiHost, buildEvents, contentHash, guardrailApproval, LOCAL_SERVER, toJsonable } from "../src/index.js";
import { cut, errorFields, providerFor, specTime } from "../src/mapping.js";
import { type RecordedSpan, scenario, scenarioNames } from "./fixtures.js";

const EMPTY = contentSha256(new Uint8Array(0));
const MARKERS = ["PROMPT-MARK", "ANSWER-MARK", "ARG-MARK", "RESULT-MARK", "BOOM-MARK", "carol", "bob", "sunny", "/v1", "bad request"];

const info = (s: RecordedSpan, workflow = "weather-desk") => ({
  traceId: s.traceId,
  spanId: s.spanId,
  parentId: s.parentId,
  startedAt: s.startedAt,
  endedAt: s.endedAt,
  error: s.error,
  workflow,
  sdkVersion: "0.0-test",
});

function eventsOf(name: string) {
  const { workflow, spans } = scenario(name);
  return spans.flatMap((s) => buildEvents(s.spanData, info(s, workflow)));
}

const wire = (events: { data: Record<string, unknown> }[]) => JSON.stringify(events.map((e) => sanitizeData(e.data)));

describe("mapping on recorded spans", () => {
  it.each(["responses_tool", "responses_stream"])("%s", (name) => {
    const { spans } = scenario(name);
    const events = eventsOf(name);
    expect(events.map((e) => e.kind)).toEqual([
      "llm.request",
      "llm.response",
      "llm.request",
      "llm.response",
      "mcp.call",
      "mcp.result",
      "llm.request",
      "llm.response",
    ]);
    const resp = spans.find((s) => s.spanData.type === "response")!;
    const [req, res] = [events[0]!.data, events[1]!.data];
    expect(req).toMatchObject({ api: "responses", provider: "openai", model: "gpt-test", request_id: resp.spanId, workflow: "weather-desk" });
    expect(res.response_id).toBe(resp.spanData._response.id);
    expect(req.body_sha256).toBe(contentHash(resp.spanData._input));
    expect(res.body_sha256).toBe(contentHash(resp.spanData._response));
    expect([res.tokens_in, res.tokens_out]).toEqual([11, 3]);
    expect(req.via).toEqual({ name: "openai-agents", version: "0.0-test" });
    expect(String(req.started_at)).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{9}Z$/);
    expect(req).not.toHaveProperty("source");
    const fn = spans.find((s) => s.spanData.type === "function")!;
    const call = events[4]!.data;
    expect(call).toMatchObject({ server: LOCAL_SERVER, tool: "lookup", call_id: fn.spanId });
    expect(call.args_sha256).toBe(contentSha256(fn.spanData.input));
    expect(events[5]!.data.result_sha256).toBe(contentSha256(fn.spanData.output));
  });

  it("failed model call keeps no provider message", () => {
    const events = eventsOf("responses_failed");
    expect(events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
    expect(events[1]!.data.error).toBe("error");
    expect(events[1]!.data.body_sha256).toBe(EMPTY);
    expect(events[1]!.data).not.toHaveProperty("response_missing");
  });

  it("chat completions and a failed tool", () => {
    const events = eventsOf("chat_broken_tool");
    const gen = events.find((e) => e.kind === "llm.request")!.data;
    expect(gen).toMatchObject({ api: "chat_completions", model: "gpt-test" });
    const result = events.find((e) => e.kind === "mcp.result")!.data;
    expect(result.error).toBe("Error running tool (non-fatal)");
  });

  it.each(["responses_withheld", "chat_withheld"])("%s marks content_withheld", (name) => {
    const events = eventsOf(name);
    expect(events.length).toBeGreaterThan(0);
    for (const e of events) {
      expect(e.data.content_withheld).toBe(true);
      for (const key of ["body_sha256", "args_sha256", "result_sha256"]) if (key in e.data) expect(e.data[key]).toBe(EMPTY);
    }
  });

  it("copies no content from any recorded span", () => {
    for (const name of scenarioNames()) {
      const w = wire(eventsOf(name));
      for (const m of MARKERS) expect(w, `${name} ${m}`).not.toContain(m);
    }
  });

  it("ignores spans that are not calls", () => {
    for (const type of ["agent", "turn", "task", "handoff", "guardrail", "custom", "speech_group"]) {
      expect(buildEvents({ type, name: "x" }, { traceId: "t", spanId: "s" })).toEqual([]);
    }
    expect(buildEvents(null, { traceId: "t", spanId: "s" })).toEqual([]);
  });
});

describe("mapping details", () => {
  it("MCP tools and listings", () => {
    const listed = buildEvents({ type: "mcp_tools", server: "notes", result: ["search"] }, { traceId: "t", spanId: "s" });
    expect(listed[0]!.data).toMatchObject({ server: "notes", tool: "tools/list", args_sha256: contentSha256({}) });
    expect(listed[1]!.data.result_sha256).toBe(contentHash(["search"]));
    const call = buildEvents(
      { type: "function", name: "search", input: "{}", output: "ok", mcp_data: { server: "notes" } },
      { traceId: "t", spanId: "s" },
    );
    expect(call[0]!.data.server).toBe("notes");
    const asString = buildEvents({ type: "function", name: "s", input: "{}", output: "", mcp_data: '{"server":"wiki"}' }, { traceId: "t", spanId: "s" });
    expect(asString[0]!.data.server).toBe("wiki");
    expect(asString[1]!.data.result_missing).toBe(true);
    const plain = buildEvents({ type: "function", input: "{}", output: "x", mcp_data: "raw" }, { traceId: "t", spanId: "s" });
    expect(plain[0]!.data).toMatchObject({ server: "raw", tool: "unknown" });
    const unknown = buildEvents({ type: "mcp_tools" }, { traceId: "t", spanId: "s" });
    expect(unknown[0]!.data.server).toBe("unknown");
  });

  it("generation, transcription and speech", () => {
    const gen = buildEvents(
      { type: "generation", input: [{ content: "x" }], model: "anthropic/claude", model_config: {}, usage: { input_tokens: 4.7, output_tokens: -1 } },
      { traceId: "t", spanId: "s", parentId: "p" },
    );
    expect(gen[0]!.data).toMatchObject({ provider: "anthropic", parent_span_id: "p", tokens_in: 4 });
    expect(gen[1]!.data).toMatchObject({ response_missing: true, tokens_out: 0 });
    const stt = buildEvents(
      { type: "transcription", input: { data: "QVVESU8=", format: "pcm" }, output: "TEXT", model: "whisper-1", model_config: { base_url: "https://api.openai.com/v1" } },
      { traceId: "t", spanId: "s" },
    );
    expect(stt[0]!.data).toMatchObject({ api: "transcription", provider: "openai", api_host: "api.openai.com" });
    expect(stt[0]!.data.body_sha256).toBe(contentSha256("QVVESU8="));
    const tts = buildEvents({ type: "speech", output: { data: "", format: "pcm" } }, { traceId: "t", spanId: "s" });
    expect(tts[0]!.data.content_withheld).toBe(true);
    expect(tts[1]!.data.content_withheld).toBe(true);
    const azure = buildEvents({ type: "generation", model_config: { base_url: "https://x.openai.azure.com/" } }, { traceId: "t", spanId: "s" });
    expect(azure[0]!.data.provider).toBe("azure-openai");
  });

  it("response span with an error and usage", () => {
    const events = buildEvents(
      { type: "response", _input: "hi", usage: { input_tokens: 2, output_tokens: 9 } },
      { traceId: "t", spanId: "s", error: { message: "Error getting response" } },
    );
    expect(events[1]!.data).toMatchObject({ error: "Error getting response", tokens_out: 0 });
    const missing = buildEvents({ type: "response", _input: "hi", response_id: "resp_9" }, { traceId: "t", spanId: "s" });
    expect(missing[1]!.data).toMatchObject({ response_missing: true, response_id: "resp_9", model: "unknown" });
  });

  it("guardrail approvals", () => {
    expect(guardrailApproval({ type: "guardrail", name: "g", triggered: false }, { traceId: "t", spanId: "s" })).toBeUndefined();
    expect(guardrailApproval({ type: "handoff" }, { traceId: "t", spanId: "s" })).toBeUndefined();
    const a = guardrailApproval({ type: "guardrail", triggered: true }, { traceId: "t", spanId: "s1" })!;
    expect(a.kind).toBe("approval.decided");
    expect(a.data).toMatchObject({ decision: "denied", approver: "guardrail:unknown", request_id: "s1", automated: true });
  });

  it("errors are allowlisted", () => {
    expect(errorFields(null)).toEqual({});
    expect(errorFields({ message: "Error running tool" })).toEqual({ error: "Error running tool" });
    expect(errorFields({ message: "carol owes 12" })).toEqual({ error: "error" });
    expect(errorFields({})).toEqual({ error: "error" });
  });

  it("helpers", () => {
    expect(apiHost("https://u:p@example.com:8443/v1?key=1")).toBe("example.com:8443");
    expect(apiHost("example.com/path")).toBe("example.com");
    expect(apiHost(undefined)).toBeUndefined();
    expect(apiHost("http://[::1")).toBeUndefined();
    expect(providerFor(undefined, "/m", "d")).toBe("d");
    expect(specTime("2026-12-22T10:00:00.5+01:00")).toBe("2026-12-22T09:00:00.500000000Z");
    expect(specTime("2026-12-22T10:00:00")).toBe("2026-12-22T10:00:00.000000000Z");
    expect(specTime("yesterday")).toBeUndefined();
    expect(specTime("2026-13-45T99:00:00Z")).toBeUndefined();
    expect(cut("é".repeat(300), 256).length).toBe(128);
    expect(toJsonable({ a: undefined, f: () => 1, n: Number.NaN, b: 10n, u: new Uint8Array([1]), d: [null, undefined] })).toEqual({
      n: "NaN",
      b: "10",
      u: contentSha256(new Uint8Array([1])),
      d: [null, null],
    });
    let deep: unknown = [];
    for (let i = 0; i < 60; i++) deep = [deep];
    expect(JSON.stringify(toJsonable(deep))).toContain("nested too deeply");
    expect(toJsonable(Symbol.iterator)).toBe("Symbol(Symbol.iterator)");
  });
});

describe("property: no content leaks", () => {
  const skeleton = wire([
    ...buildEvents({ type: "generation", input: [], output: [], model: "m" }, { traceId: "trace", spanId: "span" }),
    ...buildEvents({ type: "function", name: "t", input: "x", output: "y" }, { traceId: "trace", spanId: "span" }),
    ...buildEvents({ type: "function", name: "t", input: "x", output: "y", mcp_data: { server: "s" } }, { traceId: "trace", spanId: "span" }),
    ...buildEvents({ type: "mcp_tools", server: "s", result: [] }, { traceId: "trace", spanId: "span" }),
    ...buildEvents({ type: "response", _input: "x", _response: {} }, { traceId: "trace", spanId: "span" }),
  ]);

  it("holds for random prompts, answers, arguments and results", () => {
    const text = fc.string({ minLength: 12, maxLength: 120 });
    fc.assert(
      fc.property(text, text, text, text, (prompt, answer, args, result) => {
        const needles = [prompt, answer, args, result].map((v) => JSON.stringify(v).slice(1, -1));
        fc.pre(needles.every((n) => !skeleton.includes(n)));
        const events = [
          { type: "generation", input: [{ role: "user", content: prompt }], output: [{ content: answer }], model: "m" },
          { type: "response", _input: prompt, _response: { output: [{ text: answer }] } },
          { type: "function", name: "t", input: args, output: result },
          { type: "function", name: "t", input: args, output: result, mcp_data: { server: "s" } },
          { type: "mcp_tools", server: "s", result: [result] },
        ].flatMap((d) => buildEvents(d, { traceId: "trace", spanId: "span" }));
        const w = wire(events);
        return needles.every((n) => !w.includes(n));
      }),
      { numRuns: 100 },
    );
  });
});
