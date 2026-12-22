// SPDX-License-Identifier: Apache-2.0
/**
 * Records real `@openai/agents` spans as fixtures (`fixtures/spans.json`).
 * Skipped unless CAPTURE=1: `CAPTURE=1 pnpm vitest run test/capture.test.ts`.
 */
import { writeFileSync } from "node:fs";

import { getTraceProcessors, setTraceProcessors } from "@openai/agents";
import { describe, expect, it } from "vitest";

import { FakeOpenAI } from "./fakeOpenAI.js";
import { Recorder, runScenario, type ScenarioOptions } from "./helpers.js";

const SCENARIOS: Record<string, ScenarioOptions> = {
  responses_tool: { api: "responses" },
  responses_stream: { api: "responses", stream: true },
  responses_failed: { api: "responses", tool: "none", fail: true },
  chat_broken_tool: { api: "chat", tool: "broken" },
  chat_stream: { api: "chat", stream: true },
  responses_withheld: { api: "responses", sensitive: false },
  chat_withheld: { api: "chat", tool: "broken", sensitive: false },
};

describe.skipIf(!process.env.CAPTURE)("capture fixtures", () => {
  it("records every scenario", async () => {
    const fake = new FakeOpenAI();
    const url = await fake.start();
    const before = [...getTraceProcessors()];
    const out: Record<string, unknown> = {};
    try {
      for (const [name, options] of Object.entries(SCENARIOS)) {
        const recorder = new Recorder();
        setTraceProcessors([recorder]);
        const outcome = await runScenario(url, options);
        out[name] = { outcome, workflow: recorder.workflow, spans: recorder.spans };
      }
    } finally {
      setTraceProcessors(before);
      await fake.stop();
    }
    const raw = JSON.stringify({ scenarios: out }, null, 1).replaceAll(/127\.0\.0\.1:\d+/g, "127.0.0.1:8080");
    writeFileSync(new URL("fixtures/spans.json", import.meta.url), raw + "\n");
    expect(Object.keys(out)).toHaveLength(7);
  });
});
