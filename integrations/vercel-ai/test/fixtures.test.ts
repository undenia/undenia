// SPDX-License-Identifier: Apache-2.0
// Replays what real AI SDK releases (5.0.0, 6.0.352, 7.1.18) handed to a
// language model middleware and to tool execute functions (recorded by
// test/capture.test.ts against the fake provider) and checks the events.
import { readdirSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { contentHash } from "../src/mapping.js";
import { FIXTURE_DIR, loadFixture, MARKS, memoryRecorder, replayCall, replayTool, stringsIn } from "./helpers.js";

const files = readdirSync(FIXTURE_DIR).filter((f) => /^ai-\d+\.\d+\.\d+\.json$/.test(f));

describe.each(files)("fixture %s", (file) => {
  const fixture = loadFixture(file);

  async function run(name: string) {
    const scenario = fixture.scenarios[name]!;
    const { undenia, transport, errors } = memoryRecorder({ aiVersion: fixture.ai });
    const mw = undenia.middleware({ agentId: "invoice-bot" });
    const outcomes = [];
    for (const call of scenario.calls) outcomes.push(await replayCall(mw, call));
    for (const t of scenario.tools) await replayTool((set) => undenia.tools(set, { agentId: "invoice-bot" }), t);
    await undenia.flush();
    return { scenario, outcomes, events: transport.events, raw: transport.text, errors };
  }

  it("covers the five cases of the story", () => {
    expect(Object.keys(fixture.scenarios).sort()).toEqual(
      ["generate", "generate-error", "generate-tool", "generate-tool-error", "stream", "stream-error", "stream-tool"].sort(),
    );
  });

  it("model call: llm.request then llm.response with provider, model, usage and hashes", async () => {
    const { scenario, outcomes, events, errors } = await run("generate");
    expect(errors).toEqual([]);
    expect(outcomes[0]!.result).toEqual(scenario.calls[0]!.result);
    expect(events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
    const [req, res] = events as [any, any];
    for (const e of [req, res]) {
      expect(e.agent).toEqual({ id: "invoice-bot", name: "invoice-bot" });
      expect(e.data).toMatchObject({ provider: "openai.chat", model: "gpt-test", stream: false, via: { name: "ai-sdk", version: fixture.ai } });
      expect(e.data.source).toBeUndefined();
    }
    expect(res.data.request_id).toBe(req.data.request_id);
    expect(req.data).toMatchObject({ tokens_in: 0, tokens_out: 0 });
    expect(res.data).toMatchObject({ tokens_in: 11, tokens_out: 3, finish_reason: "stop", response_id: "chatcmpl-1", response_model: "gpt-test-2026" });
    expect(req.data.body_sha256).toBe(contentHash(scenario.calls[0]!.params));
    expect(res.data.body_sha256).toBe(contentHash([{ type: "text", text: "ANSWER-MARK-5521 alice owes 42 euros" }]));
    expect(res.data.duration_ms).toBeGreaterThanOrEqual(0);
  });

  it("streamed model call: the stream is passed through and hashed like the same generated answer", async () => {
    const gen = await run("generate");
    const { scenario, outcomes, events } = await run("stream");
    expect(outcomes[0]!.parts).toEqual(scenario.calls[0]!.parts);
    const res = events.find((e) => e.kind === "llm.response")!;
    expect(res.data).toMatchObject({ stream: true, tokens_in: 11, tokens_out: 3, finish_reason: "stop", response_id: "chatcmpl-2" });
    expect(res.data.body_sha256).toBe(gen.events[1]!.data.body_sha256);
  });

  it("tool call: mcp.call / mcp.result linked to the model's tool call id", async () => {
    for (const name of ["generate-tool", "stream-tool"]) {
      const { scenario, events } = await run(name);
      const t = scenario.tools[0]!;
      const responses = events.filter((e) => e.kind === "llm.response");
      expect(responses[0]!.data.finish_reason).toBe("tool-calls");
      expect(responses[0]!.data.tool_call_ids).toEqual([t.toolCallId]);
      const call = events.find((e) => e.kind === "mcp.call")!;
      const result = events.find((e) => e.kind === "mcp.result")!;
      expect(call.data).toMatchObject({ server: "ai-sdk:local", tool: "lookup", call_id: t.toolCallId, args_sha256: contentHash(t.input) });
      expect(result.data).toMatchObject({ call_id: t.toolCallId, args_sha256: contentHash(t.input), result_sha256: contentHash(t.output) });
      expect(result.data.error).toBeUndefined();
    }
  });

  it("failed tool call: mcp.result with the error class, never its message", async () => {
    const { scenario, events, raw } = await run("generate-tool-error");
    const t = scenario.tools[0]!;
    const result = events.find((e) => e.kind === "mcp.result")!;
    expect(result.data).toMatchObject({ tool: "broken", call_id: t.toolCallId, error: "Error", error_message_sha256: contentHash(t.error!.message) });
    expect(result.data.result_sha256).toBe(contentHash(null));
    expect(raw).not.toContain("BOOM-MARK");
  });

  it("failed model call (generate and stream): the error reaches the caller and llm.response records it", async () => {
    for (const name of ["generate-error", "stream-error"]) {
      const { outcomes, events } = await run(name);
      expect((outcomes[0]!.error as Error).name).toBe("AI_APICallError");
      expect(events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
      expect(events[1]!.data).toMatchObject({ error: "AI_APICallError", status_code: 500, tokens_out: 0, body_sha256: contentHash(null) });
    }
  });

  it("no prompt, answer, argument, result or error message appears in any event", async () => {
    for (const name of Object.keys(fixture.scenarios)) {
      const { scenario, raw } = await run(name);
      const secrets = new Set<string>(MARKS);
      for (const c of scenario.calls) stringsIn([c.params.prompt, c.result?.content, c.parts], 8, secrets);
      for (const t of scenario.tools) stringsIn([t.input, t.output, t.error?.message], 8, secrets);
      for (const s of secrets) {
        if (/^[\w.-]+$/.test(s) && !s.includes("MARK") && !s.includes("TEST")) continue; // ids and labels (tool names, call ids)
        expect(raw, `${name}: ${s}`).not.toContain(JSON.stringify(s).slice(1, -1));
      }
    }
  });
});
