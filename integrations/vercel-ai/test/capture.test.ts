// SPDX-License-Identifier: Apache-2.0
// Records what the real AI SDK hands to a language model middleware and to a
// tool's execute, against the fake provider, as a JSON fixture
// (test/fixtures/ai-<version>.json). Content is synthetic (markers), so the
// fixture holds no real prompt. Skipped unless UNDENIA_CAPTURE=1:
//
//   pnpm capture                       # with the locked AI SDK
//   pnpm add -D ai@5.0.0 @ai-sdk/openai@2.0.0 && pnpm capture   # then git checkout package.json pnpm-lock.yaml
import { writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { toJsonable } from "../src/mapping.js";
import { runScenario } from "./support/app.mjs";
import { startFakeProvider } from "./support/fake-provider.mjs";
import { aiVersion, FIXTURE_DIR, type FixtureCall, type FixtureFile, type FixtureTool } from "./helpers.js";

function plain(value: unknown): any {
  return toJsonable(value);
}

function errorOf(e: any): { name: string; message: string; statusCode?: number } {
  return { name: String(e?.name), message: String(e?.message), ...(typeof e?.statusCode === "number" ? { statusCode: e.statusCode } : {}) };
}

describe.skipIf(process.env.UNDENIA_CAPTURE !== "1")("capture fixtures", () => {
  it("records model calls and tool executions", async () => {
    const provider = await startFakeProvider();
    const out: FixtureFile = { ai: aiVersion(), provider: "@ai-sdk/openai (chat)", scenarios: {} };
    try {
      for (const [name, scenario, stream] of [
        ["generate", "answer", false],
        ["stream", "answer", true],
        ["generate-tool", "tool", false],
        ["stream-tool", "tool", true],
        ["generate-tool-error", "broken", false],
        ["generate-error", "fail", false],
        ["stream-error", "fail", true],
      ] as const) {
        const calls: FixtureCall[] = [];
        const tools: FixtureTool[] = [];
        const recorder = {
          specificationVersion: "v4",
          wrapGenerate: async ({ doGenerate, params, model }: any) => {
            const call: FixtureCall = { operation: "generate", model: { provider: model.provider, modelId: model.modelId }, params: plain({ ...params, abortSignal: undefined, headers: undefined }) };
            calls.push(call);
            try {
              const result = await doGenerate();
              call.result = plain({ ...result, request: undefined, response: { ...result.response, headers: undefined, body: undefined } });
              return result;
            } catch (e) {
              call.error = errorOf(e);
              throw e;
            }
          },
          wrapStream: async ({ doStream, params, model }: any) => {
            const call: FixtureCall = { operation: "stream", model: { provider: model.provider, modelId: model.modelId }, params: plain({ ...params, abortSignal: undefined, headers: undefined }), parts: [] };
            calls.push(call);
            try {
              const result = await doStream();
              const tap = new TransformStream({
                transform(chunk, controller) {
                  call.parts!.push(plain(chunk.type === "raw" ? { type: "raw" } : chunk));
                  controller.enqueue(chunk);
                },
              });
              return { ...result, stream: result.stream.pipeThrough(tap) };
            } catch (e) {
              call.error = errorOf(e);
              throw e;
            }
          },
        };
        const wrapTools = (set: Record<string, any>) =>
          Object.fromEntries(
            Object.entries(set).map(([tool, t]) => [
              tool,
              {
                ...t,
                execute: async (input: any, options: any) => {
                  const entry: FixtureTool = { tool, input: plain(input), toolCallId: options.toolCallId };
                  tools.push(entry);
                  try {
                    entry.output = plain(await t.execute(input, options));
                    return entry.output;
                  } catch (e) {
                    entry.error = errorOf(e);
                    throw e;
                  }
                },
              },
            ]),
          );
        await runScenario({ providerUrl: provider.url, scenario, stream, middleware: recorder, wrapTools });
        out.scenarios[name] = { calls, tools };
      }
    } finally {
      await provider.close();
    }
    expect(Object.keys(out.scenarios)).toHaveLength(7);
    writeFileSync(join(FIXTURE_DIR, `ai-${out.ai}.json`), JSON.stringify(out, null, 1) + "\n");
  });
});
