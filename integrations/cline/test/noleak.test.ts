// SPDX-License-Identifier: Apache-2.0
/**
 * Property test: whatever Cline passes (arguments, results, error texts,
 * paths, the user id, task metadata), no content string reaches an event the
 * hook sends, in either payload shape and either mode.
 */
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { runHook } from "../src/hook.js";
import { legacy, MemoryTransport, memoryFactory, sdkPost, sdkPre, tempDir } from "./helpers.js";
import { join } from "node:path";
import { writeFileSync } from "node:fs";

// Content markers: long enough, with characters a base64url hash never holds.
const secret = fc.string({ minLength: 4, maxLength: 40 }).map((s) => `SECRET ${s} #`);
const jsonish: fc.Arbitrary<unknown> = fc.letrec((tie) => ({
  value: fc.oneof({ depthSize: "small" }, secret, fc.integer(), fc.boolean(), fc.array(tie("value"), { maxLength: 3 }), fc.dictionary(fc.constantFrom<string>("path", "content", "query", "x"), tie("value"), { maxKeys: 3 })),
})).value;

function contains(haystack: string, needle: unknown): boolean {
  if (typeof needle === "string") return haystack.includes(needle) || haystack.includes(JSON.stringify(needle).slice(1, -1));
  if (Array.isArray(needle)) return needle.some((n) => contains(haystack, n));
  if (needle !== null && typeof needle === "object") return Object.values(needle).some((n) => contains(haystack, n));
  return false;
}

describe("no content leaves the process", () => {
  it("in any event, for any payload", async () => {
    const dir = tempDir();
    const configs = ["post", "pre-and-post"].map((mode) => {
      const path = join(dir, `${mode}.json`);
      writeFileSync(path, JSON.stringify({ mode, state_dir: join(dir, mode), timeout_ms: 500 }));
      return path;
    });
    await fc.assert(
      fc.asyncProperty(
        jsonish,
        jsonish,
        secret,
        secret,
        secret,
        fc.constantFrom("run_commands", "editor", "records__lookup", "execute_command", "use_mcp_tool"),
        fc.boolean(),
        async (args, result, errorText, path, user, tool, useLegacy) => {
          const payloads = useLegacy
            ? [
                legacy("PreToolUse", { userId: user, workspaceRoots: [path], preToolUse: { toolName: tool, parameters: { a: JSON.stringify(args), server_name: "s" } } }),
                legacy("PostToolUse", {
                  userId: user,
                  workspaceRoots: [path],
                  postToolUse: { toolName: tool, parameters: { a: JSON.stringify(args) }, result: `${errorText} ${JSON.stringify(result)}`, success: false, executionTimeMs: 1 },
                }),
              ]
            : [
                sdkPre({ userId: user, workspaceRoots: [path], tool_call: { id: "c", name: tool, input: args } }),
                sdkPost({ userId: user, workspaceRoots: [path], tool_result: { id: "c", name: tool, input: args, output: result, error: errorText, durationMs: 1 } }),
              ];
          const transport = new MemoryTransport();
          for (const configPath of configs) {
            for (const p of payloads) await runHook({ input: JSON.stringify(p), configPath, env: {}, clientFactory: memoryFactory(transport) });
          }
          const sent = transport.raw.join("\n");
          expect(transport.raw.length).toBeGreaterThanOrEqual(4);
          for (const value of [args, result, errorText, path, user]) expect(contains(sent, value)).toBe(false);
        },
      ),
      { numRuns: 150 },
    );
  });
});
