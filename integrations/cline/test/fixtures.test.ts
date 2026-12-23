// SPDX-License-Identifier: Apache-2.0
/**
 * The mapping on payloads captured from real Cline runs (e2e/run.mjs
 * --fixtures; arguments, results, error texts, paths and the user id
 * replaced). One file per Cline version: the SDK runtime (Cline CLI 3.x) and
 * the legacy core (Cline CLI 2.x, the same hook format as Cline for VS Code).
 */
import { describe, expect, it } from "vitest";

import { buildEvents, type DeclaredEvent, type PendingCalls, phaseOf } from "../src/mapping.js";
import { fixtures } from "./helpers.js";

class MemPending implements PendingCalls {
  private readonly entries: [string, string][] = [];
  put(key: string, id: string): void {
    this.entries.push([key, id]);
  }
  take(key: string): string | undefined {
    const at = this.entries.findIndex((e) => e[0] === key);
    return at < 0 ? undefined : this.entries.splice(at, 1)[0]![1];
  }
}

const all = fixtures();

describe("captured fixtures", () => {
  it("cover both payload shapes", () => {
    expect(new Set(all.map((f) => f.flavor))).toEqual(new Set(["sdk", "legacy"]));
  });

  describe.each(all.map((f) => [`${f.flavor} ${f.cline_version}`, f] as const))("Cline %s", (_name, fx) => {
    const sdk = fx.flavor === "sdk";
    // Recent 3.x releases end a task with the submit_and_exit tool.
    const submits = JSON.stringify(fx.scenarios.post).includes("submit_and_exit");

    it("every payload is a tool hook with no content left", () => {
      for (const payloads of Object.values(fx.scenarios)) {
        for (const p of payloads) {
          expect(phaseOf(p)).toBeDefined();
          const text = JSON.stringify(p);
          for (const mark of ["SHELL-OUT-MARK", "ARG-MARK", "FILE-CONTENT-MARK", "MCP-ARG-MARK", "MCP-RESULT-MARK", "PROMPT-MARK", "/tmp/undenia-cline"]) {
            expect(text).not.toContain(mark);
          }
        }
      }
    });

    it("post mode: built-in tools declared, the gateway-routed MCP server skipped", () => {
      const events: DeclaredEvent[] = fx.scenarios.post!.flatMap((p, i) =>
        buildEvents(p, { mode: "post", skipServers: ["records"], unique: String(i), clineVersion: fx.cline_version }),
      );
      const calls = events.filter((e) => e.kind === "mcp.call").map((e) => e.data);
      const results = events.filter((e) => e.kind === "mcp.result").map((e) => e.data);
      expect(calls.map((c) => c.tool)).toEqual(
        sdk ? ["run_commands", "run_commands", "editor", "read_files", ...(submits ? ["submit_and_exit"] : [])] : ["execute_command", "execute_command", "write_to_file", "read_file"],
      );
      expect(results.map((r) => r.status)).toEqual(["ok", "error", "ok", "error", ...(submits ? ["ok"] : [])]);
      expect(results.slice(0, 2).map((r) => r.exit_code)).toEqual([0, 3]);
      expect(results[1]!.error).toBe(sdk ? "item_failed" : "command_failed");
      expect(results[3]!.error).toBe(sdk ? "item_failed" : "tool_error");
      expect(calls.every((c) => c.server === "cline:local" && typeof c.task_id === "string")).toBe(true);
      expect(calls.map((c) => c.call_id)).toEqual(results.map((r) => r.call_id));
      if (sdk) {
        expect(calls.map((c) => c.call_id)).toEqual(["call_0", "call_1", "call_2", "call_3", ...(submits ? ["call_5"] : [])]);
        expect(calls.every((c) => typeof c.cline_agent_id === "string" && c.iteration !== undefined)).toBe(true);
        expect(calls[0]!.via).toEqual({ name: "cline", version: fx.cline_version });
      } else {
        expect(calls.every((c) => c.call_id_derived === true)).toBe(true);
        expect(calls[0]!.model_provider).toBe("openai");
        expect((calls[0]!.via as { version: string }).version).toMatch(/^\d+\.\d+\.\d+$/);
      }
      expect(results.every((r) => typeof r.duration_ms === "number")).toBe(true);
    });

    it("post mode, nothing skipped: the MCP call is declared with its server", () => {
      const events = fx.scenarios.post!.flatMap((p, i) => buildEvents(p, { mode: "post", unique: String(i) }));
      const mcp = events.find((e) => e.data.mcp_server === "records");
      expect(mcp?.data).toMatchObject({ server: "cline:local", mcp_server: "records", mcp_tool: "lookup" });
    });

    it("pre-and-post mode: each call declared before its result, same id", () => {
      const pending = new MemPending();
      const events = fx.scenarios.pre!.flatMap((p, i) => buildEvents(p, { mode: "pre-and-post", unique: String(i), pending }));
      expect(events.length).toBeGreaterThanOrEqual(2);
      for (let i = 0; i < events.length; i += 2) {
        expect([events[i]!.kind, events[i + 1]!.kind]).toEqual(["mcp.call", "mcp.result"]);
        expect(events[i]!.data.declared_before_call).toBe(true);
        expect(events[i]!.data.call_id).toBe(events[i + 1]!.data.call_id);
      }
    });
  });
});
