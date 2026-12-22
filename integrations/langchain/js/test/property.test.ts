// SPDX-License-Identifier: Apache-2.0
// Property: no prompt, answer, tool argument or result appears in any emitted event.
import { AIMessage, HumanMessage, SystemMessage } from "@langchain/core/messages";
import { tool } from "@langchain/core/tools";
import { FakeStreamingChatModel } from "@langchain/core/utils/testing";
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { z } from "zod";

import { eventsOf, memoryHandler } from "./helpers.js";

const chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 éàü@.-".split("");
const secret = fc
  .array(fc.constantFrom(...chars), { minLength: 12, maxLength: 120 })
  .map((a) => a.join(""))
  .filter((s) => s.trim().length >= 12);

describe("no content leaks", () => {
  it("holds for any prompt, answer, argument and result", async () => {
    await fc.assert(
      fc.asyncProperty(secret, secret, secret, secret, secret, fc.boolean(), fc.boolean(), async (system, prompt, answer, arg, result, stream, strict) => {
        const { handler, transport } = memoryHandler({ strict });
        const config = { callbacks: [handler], configurable: { thread_id: prompt } };
        const model = new FakeStreamingChatModel({ responses: [new AIMessage(answer)], sleep: 0 });
        const messages = [new SystemMessage(system), new HumanMessage(prompt)];
        if (stream) {
          for await (const _ of await model.stream(messages, config)) {
            // consume
          }
        } else {
          await model.invoke(messages, config);
        }
        const echo = tool(async () => result, { name: "echo", description: "Echo.", schema: z.object({ value: z.string() }) });
        await echo.invoke({ value: arg }, config);
        await eventsOf(handler, transport);
        expect(transport.lines).toHaveLength(4);
        const wire = transport.wire;
        for (const value of [system, prompt, answer, arg, result]) {
          expect(wire).not.toContain(value);
          expect(wire).not.toContain(value.trim());
          // JSON-escaped form too (non-ASCII characters)
          expect(wire).not.toContain(JSON.stringify(value).slice(1, -1));
        }
      }),
      { numRuns: 60 },
    );
  });
});
