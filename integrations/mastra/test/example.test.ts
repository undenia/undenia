// SPDX-License-Identifier: Apache-2.0
// The quickstart example, against the fake provider.
import { afterAll, beforeAll, expect, it } from "vitest";

import { main } from "../examples/quickstart.mjs";
import { ANSWER_TEXT, SCENARIOS, startFakeProvider } from "./support/fake-provider.mjs";
import { MemoryTransport, memoryFactory } from "./helpers.js";

let provider: Awaited<ReturnType<typeof startFakeProvider>>;

beforeAll(async () => {
  (SCENARIOS as Record<string, unknown>).weather = [[["weather", { city: "Lyon" }]]];
  provider = await startFakeProvider();
});

afterAll(async () => {
  await provider.close();
});

it("records the quickstart's model calls and tool call", async () => {
  const transport = new MemoryTransport();
  const answer = await main({
    question: "SCENARIO:weather What is the weather in Lyon?",
    exporterOptions: { clientFactory: memoryFactory(transport) },
    model: { id: "openai/gpt-test", url: provider.url, apiKey: "test-key-not-secret", api: "chat" },
  });
  expect(answer).toBe(ANSWER_TEXT);
  const kinds = transport.events.map((e) => e.kind as string).sort();
  expect(kinds).toEqual(["llm.request", "llm.request", "llm.response", "llm.response", "mcp.call", "mcp.result"]);
  expect(transport.events.every((e) => e.agent.id === "weather-agent")).toBe(true);
  expect(transport.events.find((e) => e.kind === "mcp.call").data.tool).toBe("weather");
  expect(transport.raw).not.toContain("Lyon");
});
