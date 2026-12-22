// SPDX-License-Identifier: Apache-2.0
// Compile-time check (pnpm typecheck) that the middleware and the wrapped
// tools are accepted where the installed AI SDK expects them, and that the
// tools keep their types; plus a run of the same code.
import { createOpenAI } from "@ai-sdk/openai";
import { generateText, stepCountIs, tool, wrapLanguageModel } from "ai";
import { describe, expect, it } from "vitest";
import { z } from "zod";

import { startFakeProvider } from "./support/fake-provider.mjs";
import { memoryRecorder } from "./helpers.js";

describe("types", () => {
  it("wrapLanguageModel and generateText accept the connector's middleware and tools", async () => {
    const provider = await startFakeProvider();
    try {
      const { undenia, transport } = memoryRecorder();
      const openai = createOpenAI({ baseURL: provider.url, apiKey: "test-key-not-secret" });
      const model = wrapLanguageModel({ model: openai.chat("gpt-test"), middleware: [undenia.middleware({ agentId: "typed" })] });
      const tools = undenia.tools({
        lookup: tool({
          description: "Look up",
          inputSchema: z.object({ query: z.string() }),
          execute: async ({ query }) => ({ found: query.length }),
        }),
      });
      const result = await generateText({ model, tools, prompt: "SCENARIO:tool hello", stopWhen: stepCountIs(2), maxRetries: 0 });
      // The wrapped tool set keeps the type of the original one.
      const original: typeof tools.lookup.execute = tools.lookup.execute;
      expect(typeof original).toBe("function");
      expect(result.steps[0]?.toolResults[0]?.output).toEqual({ found: "TOOL-ARG-MARK-7781".length });
      await undenia.flush();
      expect(transport.events.map((e) => e.kind)).toContain("mcp.result");
    } finally {
      await provider.close();
    }
  });
});
