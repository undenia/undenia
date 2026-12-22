// SPDX-License-Identifier: Apache-2.0
// The connector inside a real Vercel AI SDK (the installed release: CI runs
// the lowest supported, the locked and the latest) with the real OpenAI
// provider package, pointed at a fake provider on loopback. No network, no key.
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { contentHash } from "../src/mapping.js";
import { RESULT, runScenario } from "./support/app.mjs";
import { ANSWER_TEXT, startFakeProvider, TOOL_ARG } from "./support/fake-provider.mjs";
import { aiVersion, MARKS, memoryRecorder } from "./helpers.js";

let provider: Awaited<ReturnType<typeof startFakeProvider>>;

beforeAll(async () => {
  provider = await startFakeProvider();
});
afterAll(async () => {
  await provider.close();
});

async function scenario(o: { scenario?: string; stream?: boolean; stopAfterParts?: number; providerOptions?: unknown; agentId?: string; extra?: unknown; abort?: AbortController }) {
  const { undenia, transport, errors } = memoryRecorder();
  const agent = o.agentId ? { agentId: o.agentId } : {};
  const out = await runScenario({
    providerUrl: provider.url,
    scenario: o.scenario,
    stream: o.stream,
    stopAfterParts: o.stopAfterParts,
    providerOptions: o.providerOptions,
    extra: o.extra,
    abort: o.abort,
    middleware: undenia.middleware(agent),
    wrapTools: (tools: Record<string, unknown>) => undenia.tools(tools, agent),
  });
  // The AI SDK cancels or drains an abandoned model stream asynchronously.
  if (o.stopAfterParts) await new Promise((r) => setTimeout(r, 200));
  await undenia.flush();
  return { out, events: transport.events, raw: transport.text, errors, undenia };
}

describe(`AI SDK ${aiVersion()}`, () => {
  for (const stream of [false, true]) {
    const mode = stream ? "streamText" : "generateText";

    it(`${mode}: one model call becomes llm.request + llm.response`, async () => {
      const { out, events, errors } = await scenario({ stream, agentId: "support-bot" });
      expect(out.error).toBeUndefined();
      expect(out.text).toBe(ANSWER_TEXT);
      expect(errors).toEqual([]);
      expect(events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
      const [req, res] = events as [any, any];
      expect(req.agent.id).toBe("support-bot");
      expect(res.data).toMatchObject({
        provider: "openai.chat",
        model: "gpt-test",
        request_id: req.data.request_id,
        tokens_in: 11,
        tokens_out: 3,
        finish_reason: "stop",
        response_model: "gpt-test-2026",
        stream,
        via: { name: "ai-sdk", version: aiVersion() },
      });
      expect(res.data.body_sha256).toBe(contentHash([{ type: "text", text: ANSWER_TEXT }]));
    });

    it(`${mode}: a tool call is declared between the two model calls, linked by its id`, async () => {
      const { out, events } = await scenario({ scenario: "tool", stream });
      expect(out.text).toBe(ANSWER_TEXT);
      const kinds = events.map((e) => e.kind);
      if (stream) {
        // AI SDK 5 and 6 run the tool while the model's stream is still open.
        expect([...kinds].sort()).toEqual(["llm.request", "llm.request", "llm.response", "llm.response", "mcp.call", "mcp.result"]);
        expect(kinds.indexOf("mcp.call")).toBeGreaterThan(0);
      } else {
        expect(kinds).toEqual(["llm.request", "llm.response", "mcp.call", "mcp.result", "llm.request", "llm.response"]);
      }
      const first = events.find((e) => e.kind === "llm.response")!;
      const call = events.find((e) => e.kind === "mcp.call")!;
      const result = events.find((e) => e.kind === "mcp.result")!;
      expect(first.data.tool_call_ids).toEqual([call.data.call_id]);
      expect(call.data).toMatchObject({ server: "ai-sdk:local", tool: "lookup", args_sha256: contentHash({ query: TOOL_ARG }) });
      expect(result.data).toMatchObject({ call_id: call.data.call_id, result_sha256: contentHash(`${RESULT} for ${TOOL_ARG}`) });
      expect(call.agent.id).toBe("ai-sdk");
    });

    it(`${mode}: a failing tool is declared with its error and the AI SDK goes on`, async () => {
      const { out, events } = await scenario({ scenario: "broken", stream });
      expect(out.toolErrors).toBe(1);
      expect(out.text).toBe(ANSWER_TEXT);
      const result = events.find((e) => e.kind === "mcp.result")!;
      expect(result.data).toMatchObject({ tool: "broken", error: "Error", result_sha256: contentHash(null) });
    });

    it(`${mode}: a provider error reaches the application unchanged and is declared`, async () => {
      const { out, events } = await scenario({ scenario: "fail", stream });
      expect(out.error).toBe("AI_APICallError");
      const res = events.find((e) => e.kind === "llm.response")!;
      expect(res.data).toMatchObject({ error: "AI_APICallError", status_code: 500 });
    });
  }

  it("streamText: a reader that stops early still gets its llm.response", async () => {
    const { out, events } = await scenario({ stream: true, stopAfterParts: 3 });
    expect(out.error).toBeUndefined();
    expect(events.map((e) => e.kind)).toEqual(["llm.request", "llm.response"]);
  });

  it("streamText: an aborted call is declared as aborted or failed", async () => {
    const abort = new AbortController();
    const { events } = await scenario({ stream: true, stopAfterParts: 3, extra: { abortSignal: abort.signal }, abort });
    const res = events.find((e) => e.kind === "llm.response")!;
    expect(res.data.aborted === true || typeof res.data.error === "string").toBe(true);
  });

  it("providerOptions.undenia.agentId names the agent of one call", async () => {
    const { events } = await scenario({ providerOptions: { undenia: { agentId: "billing-bot" } }, agentId: "support-bot" });
    expect(events.every((e) => e.agent.id === "billing-bot")).toBe(true);
  });

  it("no prompt, system prompt, answer, argument, result or key appears in any event", async () => {
    for (const s of ["answer", "tool", "broken", "fail"]) {
      for (const stream of [false, true]) {
        const { raw } = await scenario({ scenario: s, stream });
        for (const mark of [...MARKS, "SCENARIO:"]) expect(raw).not.toContain(mark);
      }
    }
  });
});
