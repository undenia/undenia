// SPDX-License-Identifier: Apache-2.0
// Property: no prompt, system prompt, tool definition, answer, reasoning,
// tool argument, tool result or error message reaches an emitted event,
// whatever its content, in generated and streamed calls.
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { drain, memoryRecorder, streamOf } from "./helpers.js";

// Content strings: long enough not to collide with ids, labels or hashes by chance.
const content = fc.string({ minLength: 12, maxLength: 80 }).filter((s) => s.trim().length >= 12 && !/^[A-Za-z0-9_-]+$/.test(s));

describe("no content leaks", () => {
  it("property: random content never appears in events", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.record({ prompt: content, system: content, answer: content, reasoning: content, args: content, output: content, error: content, toolDescription: content }),
        fc.boolean(),
        async (c, stream) => {
          const { undenia, transport } = memoryRecorder();
          const params = {
            prompt: [
              { role: "system", content: c.system },
              { role: "user", content: [{ type: "text", text: c.prompt }] },
            ],
            tools: [{ type: "function", name: "lookup", description: c.toolDescription, inputSchema: { type: "object" } }],
            headers: { "x-secret": c.error },
          };
          const model = { provider: "p.chat", modelId: "m" };
          const content = [
            { type: "reasoning", text: c.reasoning },
            { type: "text", text: c.answer },
            { type: "tool-call", toolCallId: "call_1", toolName: "lookup", input: JSON.stringify({ q: c.args }) },
          ];
          const parts = [
            { type: "reasoning-start", id: "r" },
            { type: "reasoning-delta", id: "r", delta: c.reasoning },
            { type: "text-delta", id: "0", delta: c.answer },
            { type: "tool-call", toolCallId: "call_1", toolName: "lookup", input: JSON.stringify({ q: c.args }) },
            { type: "error", error: new Error(c.error) },
            { type: "finish", finishReason: "tool-calls", usage: { inputTokens: 1, outputTokens: 2 } },
          ];
          const mw = undenia.middleware();
          const doGenerate = () => Promise.resolve({ content, finishReason: "tool-calls", usage: {}, response: { id: "r1" } });
          const doStream = () => Promise.resolve({ stream: streamOf(parts) });
          if (stream) await drain((await mw.wrapStream({ doGenerate, doStream, params, model })).stream);
          else await mw.wrapGenerate({ doGenerate, doStream, params, model });
          await mw.wrapGenerate({ doGenerate: () => Promise.reject(new Error(c.error)), doStream, params, model }).catch(() => undefined);
          const tools = undenia.tools({
            lookup: { execute: (input: { q: string }, _options?: { toolCallId: string }) => `${c.output}:${input.q}` },
            broken: {
              execute: () => {
                throw new Error(c.error);
              },
            },
          });
          tools.lookup.execute({ q: c.args }, { toolCallId: "call_1" });
          try {
            tools.broken.execute();
          } catch {
            // expected
          }
          await undenia.flush();
          const raw = transport.text;
          expect(transport.raw.length).toBe(8);
          for (const secret of Object.values(c)) expect(raw).not.toContain(JSON.stringify(secret).slice(1, -1));
        },
      ),
      { numRuns: 150 },
    );
  });
});
