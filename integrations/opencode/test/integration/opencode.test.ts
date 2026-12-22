// SPDX-License-Identifier: Apache-2.0
/**
 * Integration tests against the real `opencode` binary (OPENCODE_BIN or
 * `opencode` on PATH), headless (`opencode run --format json`), with:
 * - this package loaded as a plugin from its directory (build it first);
 * - a fake OpenAI-compatible provider (no network, no API key);
 * - a fake MCP server;
 * - a Unix socket standing in for the local Undenia sensor.
 *
 *     pnpm build && OPENCODE_BIN=$(which opencode) pnpm test:integration
 */
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { contentSha256, sha256B64url } from "@undenia/sdk";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

// @ts-expect-error untyped test support module
import { startCollector } from "../support/collector.mjs";
// @ts-expect-error untyped test support module
import { ANSWER_TEXT, SCENARIOS, startFakeProvider } from "../support/fake-provider.mjs";
// @ts-expect-error untyped test support module
import { opencodeVersion, PROVIDER_KEY, runOpencode, SECRET_FILE_TEXT } from "../support/opencode.mjs";

const pkgDir = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const version = opencodeVersion() as string;

let provider: any;
let collector: any;

beforeAll(async () => {
  if (!existsSync(join(pkgDir, "dist", "index.js"))) throw new Error("run `pnpm build` first");
  provider = await startFakeProvider();
  collector = await startCollector();
});
afterAll(async () => {
  await provider?.close();
  await collector?.close();
});

interface Run {
  code: number | string;
  stdout: string;
  stderr: string;
  proj: string;
  /** JSON events printed by `opencode run --format json`. */
  output: any[];
  /** Declared events received by the stand-in sensor. */
  events: any[];
  raw: string;
}

async function run(scenario: string, options: Record<string, unknown> = {}, extra: Record<string, unknown> = {}): Promise<Run> {
  collector.clear();
  const result = await runOpencode({
    scenario,
    providerUrl: provider.url,
    plugins: [[`file://${pkgDir}`, options]],
    env: { UNDENIA_ENDPOINT: collector.endpoint, ...(extra.env as object) },
    ...extra,
  });
  // The plugin flushes on session.idle and on dispose; give the socket a moment.
  await new Promise((r) => setTimeout(r, 1500));
  return { ...result, output: result.events as any[], events: collector.events as any[], raw: (collector.raw as string[]).join("\n") };
}

function toolEvents(events: any[], tool: string) {
  return events.filter((e) => e.data.tool === tool);
}

describe(`OpenCode ${version}`, () => {
  it("bash: mcp.call and mcp.result reach the sensor, with hashes only", async () => {
    const r = await run("bash");
    expect(r.code, r.stderr.slice(-2000)).toBe(0);
    const bash = toolEvents(r.events, "bash");
    expect(bash.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    const [call, result] = bash;
    const args = SCENARIOS.bash[0][0][1];
    expect(call.type).toBe("declared");
    expect(call.agent.id).toBe("opencode/build");
    expect(call.data).toMatchObject({ server: "opencode:local", call_id: result.data.call_id, args_sha256: contentSha256(args), opencode_agent: "build" });
    expect(call.data.via).toEqual({ name: "opencode", version });
    expect(result.data.result_sha256).toBe(sha256B64url(new TextEncoder().encode("TOOL-OUT-MARK-1\n")));
    expect(result.data.exit_code).toBe(0);
    for (const s of ["TOOL-OUT-MARK", "SCENARIO:", ANSWER_TEXT, PROVIDER_KEY]) expect(r.raw).not.toContain(s);
  });

  it("read of a missing file: the tool error is declared as a result with error", async () => {
    const r = await run("read-missing");
    const read = toolEvents(r.events, "read");
    expect(read.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    expect(read[1].data.error).toBe("tool_error");
    expect(r.raw).not.toContain("no-such-file");
  });

  it("read: file content is hashed", async () => {
    const r = await run("read");
    const read = toolEvents(r.events, "read");
    expect(read.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    expect(read[1].data).not.toHaveProperty("error");
    expect(r.raw).not.toContain("SECRET-CONTENT-MARK");
    expect(r.raw).not.toContain(SECRET_FILE_TEXT.split(" ")[1]);
  });

  it("MCP tool calls go through the plugin hooks", async () => {
    const r = await run("mcp");
    const mcp = r.events.filter((e) => e.data.server === "fakemcp");
    expect(mcp.map((e) => [e.kind, e.data.tool])).toEqual([
      ["mcp.call", "lookup"],
      ["mcp.result", "lookup"],
    ]);
    expect(r.raw).not.toContain("MCP-ARG-MARK");
    expect(r.raw).not.toContain("MCP-RESULT-MARK");
  });

  it("subagents (task tool, anomalyco/opencode#5894): their tool calls are recorded", async () => {
    const r = await run("subagent");
    const task = toolEvents(r.events, "task");
    const bash = toolEvents(r.events, "bash");
    expect(task.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    expect(bash.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    expect(bash[0].data.parent_session_id).toBe(task[0].data.session_id);
    expect(bash[0].agent.id).toBe("opencode/general");
    expect(bash[0].data.declared_from).toBeUndefined();
  });

  it("permission prompts become approval.requested / approval.decided", async () => {
    const r = await run("bash", {}, { permission: { bash: "ask" } });
    const kinds = r.events.map((e) => e.kind);
    expect(kinds).toContain("approval.requested");
    expect(kinds).toContain("approval.decided");
    const decided = r.events.find((e) => e.kind === "approval.decided");
    expect(decided.data).toMatchObject({ action: "opencode.permission.bash", decision: "rejected" });
    expect(toolEvents(r.events, "bash").at(-1).data.error).toBe("tool_error");
  });

  it("strict mode, Undenia up: the tool runs", async () => {
    const r = await run("write", { strict: true });
    const write = toolEvents(r.events, "write");
    expect(write.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    expect(write[0].data.declared_before_call).toBe(true);
    expect(existsSync(join(r.proj, "out.txt"))).toBe(true);
  });

  it("strict mode, Undenia down: the tool is blocked and never runs", async () => {
    const r = await run("write", { strict: true, strictTimeout: 1 }, { env: { UNDENIA_ENDPOINT: `unix://${join(sockDir(), "nobody.sock")}` } });
    expect(existsSync(join(r.proj, "out.txt"))).toBe(false);
    expect(r.events).toEqual([]);
    const toolUse = r.output.find((e: any) => e.type === "tool_use" && e.part?.tool === "write");
    expect(toolUse.part.state.status).toBe("error");
    expect(toolUse.part.state.error).toMatch(/Undenia strict mode/);
  });

  it("default mode, Undenia down: OpenCode works as usual", async () => {
    const r = await run("write", {}, { env: { UNDENIA_ENDPOINT: `unix://${join(sockDir(), "nobody.sock")}` } });
    expect(r.code).toBe(0);
    expect(existsSync(join(r.proj, "out.txt"))).toBe(true);
    expect(readFileSync(join(r.proj, "out.txt"), "utf8")).toContain("WRITTEN-MARK");
  });
});

function sockDir(): string {
  return dirname(collector.endpoint.slice("unix://".length));
}
