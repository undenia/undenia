// SPDX-License-Identifier: Apache-2.0
// Runs examples/quickstart.mjs as a user would (importing `@undenia/ai-sdk`,
// which needs `pnpm build`), against the fake provider, with the local
// sensor replaced by a socket that collects what it receives.
import { execFile } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";

import { describe, expect, it } from "vitest";

import { contentHash } from "../src/mapping.js";
import { ANSWER_TEXT, startFakeProvider, TOOL_ARG } from "./support/fake-provider.mjs";
import { here } from "./helpers.js";

const built = existsSync(join(here, "..", "dist", "index.js"));

describe("examples", () => {
  it.skipIf(!built && !process.env.CI)("quickstart.mjs records its model calls and its tool call", async () => {
    expect(built).toBe(true);
    const dir = mkdtempSync(join(tmpdir(), "undenia-ai-sdk-example-"));
    const sock = join(dir, "sdk.sock");
    const lines: string[] = [];
    const server = createServer((s) => {
      let buf = "";
      s.on("data", (d: Buffer) => (buf += d.toString()));
      s.on("end", () => lines.push(...buf.split("\n").filter(Boolean)));
    });
    await new Promise<void>((r) => server.listen(sock, r));
    const provider = await startFakeProvider();
    try {
      const { stdout } = await promisify(execFile)(process.execPath, [join(here, "..", "examples", "quickstart.mjs"), "SCENARIO:invoice what does ACME owe?"], {
        env: { ...process.env, OPENAI_BASE_URL: provider.url, OPENAI_API_KEY: "test-key-not-secret", UNDENIA_ENDPOINT: `unix://${sock}` },
      });
      expect(stdout.trim()).toBe(ANSWER_TEXT);
      await new Promise((r) => setTimeout(r, 100));
      const events = lines.map((l) => JSON.parse(l) as { kind: string; agent: { id: string }; data: Record<string, unknown> });
      expect(events.map((e) => e.kind)).toEqual(["llm.request", "llm.response", "mcp.call", "mcp.result", "llm.request", "llm.response"]);
      expect(events.every((e) => e.agent.id === "invoice-bot")).toBe(true);
      expect(events[2]!.data.args_sha256).toBe(contentHash({ customer: TOOL_ARG }));
    } finally {
      await provider.close();
      server.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
