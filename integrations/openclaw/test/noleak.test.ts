// SPDX-License-Identifier: Apache-2.0
// Property: whatever OpenClaw passes to the hooks, no prompt, history, answer,
// tool argument, result, error message or configured token appears in clear in
// any byte the connector sends.
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { connect } from "./helpers.js";

// Content strings start with a marker so they cannot collide with labels or
// base64url hashes by chance.
const secret = fc.string({ minLength: 1, maxLength: 40 }).map((s) => `SECRET§${s}`);
const content = fc.oneof(
  secret,
  fc.array(secret, { maxLength: 4 }),
  fc.dictionary(fc.string({ maxLength: 8 }), secret, { maxKeys: 4 }),
  fc.record({ role: fc.constant("user"), content: fc.array(fc.record({ type: fc.constant("text"), text: secret }), { maxLength: 3 }) }),
);

describe("no content leaves the process", () => {
  it("for any hook payload", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.record({
          system: secret,
          prompt: secret,
          history: fc.array(content, { maxLength: 4 }),
          answer: fc.array(secret, { maxLength: 3 }),
          last: content,
          params: fc.dictionary(fc.string({ maxLength: 8 }), content, { maxKeys: 4 }),
          result: content,
          error: secret,
          errorMessage: secret,
          token: secret,
        }),
        async (p) => {
          const { api, transport, handle } = connect({ token: p.token, agentId: "agent" });
          const ctx = { agentId: "agent", sessionId: "s", runId: "r" };
          await api.fire("llm_input", { runId: "r", sessionId: "s", provider: "p", model: "m", systemPrompt: p.system, prompt: p.prompt, historyMessages: p.history, tools: [p.last] }, ctx);
          await api.fire("before_tool_call", { toolName: "exec", params: p.params, runId: "r", toolCallId: "c" }, ctx);
          await api.fire("after_tool_call", { toolName: "exec", params: p.params, runId: "r", toolCallId: "c", result: p.result, error: p.error }, ctx);
          await api.fire(
            "llm_output",
            { runId: "r", sessionId: "s", provider: "p", model: "m", assistantTexts: p.answer, lastAssistant: { content: p.last, stopReason: "error", errorMessage: p.errorMessage, errorBody: p.errorMessage } },
            ctx,
          );
          await handle.close();
          expect(transport.raw).toHaveLength(4);
          expect(transport.text).not.toContain("SECRET§");
        },
      ),
      { numRuns: 150 },
    );
  });
});
