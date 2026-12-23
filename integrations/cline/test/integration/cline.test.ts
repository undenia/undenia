// SPDX-License-Identifier: Apache-2.0
/**
 * Integration test: the real Cline CLI (CLINE_BIN) runs a task headless
 * against the fake provider, with the hooks installed by
 * `undenia-cline-hooks install`; the declared events go to a local socket
 * (the sensor's protocol: one JSON event per line). No gateway, no network.
 * The end-to-end check (e2e/run.mjs) adds the gateway and the verifiers.
 */
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import net from "node:net";
import { join } from "node:path";

import { contentSha256 } from "@undenia/sdk";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

// @ts-expect-error untyped test support module
import { captureHooks, clineInfo, configureProvider, makeHome, readJsonl, runCline } from "../support/cline.mjs";
// @ts-expect-error untyped test support module
import { FILE_CONTENT, FILE_NAME, SHELL_CMD, SHELL_OUT, startFakeProvider } from "../support/fake-provider.mjs";
import { tempDir } from "../helpers.js";

const cliJs = join(import.meta.dirname, "..", "..", "dist", "cli.js");
const enabled = Boolean(process.env.CLINE_BIN) && existsSync(cliJs) && process.platform !== "win32";

interface Collector {
  path: string;
  lines: string[];
  close: () => Promise<void>;
}

async function collector(dir: string): Promise<Collector> {
  const path = join(dir, "sensor.sock");
  const lines: string[] = [];
  const server = net.createServer((socket) => {
    let buf = "";
    socket.on("data", (c) => {
      buf += c.toString();
      const parts = buf.split("\n");
      buf = parts.pop() ?? "";
      lines.push(...parts.filter(Boolean));
    });
  });
  await new Promise<void>((r) => server.listen(path, () => r()));
  return { path, lines, close: () => new Promise((r) => server.close(() => r())) };
}

describe.skipIf(!enabled)("real Cline CLI", () => {
  const work = tempDir("undenia-cline-it-");
  let provider: Awaited<ReturnType<typeof startFakeProvider>>;
  let sensor: Collector;
  const current = { proj: "." };

  beforeAll(async () => {
    provider = await startFakeProvider({ workdir: () => current.proj });
    sensor = await collector(work);
  });
  afterAll(async () => {
    await provider.close();
    await sensor.close();
  });

  it("declares every built-in tool call, hashes only", async () => {
    const info = clineInfo();
    const h = makeHome(work, "it");
    current.proj = h.proj;
    configureProvider(info, h, { baseUrl: `${provider.url}/v1`, key: "unused-key", model: "fake-local" });
    // Cline CLI 3.x reads ~/Documents/Cline/Hooks; the legacy core finds the Documents folder like `install` does by default.
    const dirArgs = info.flavor === "legacy" ? [] : ["--hooks-dir", join(h.home, "Documents", "Cline", "Hooks")];
    execFileSync(process.execPath, [cliJs, "install", ...dirArgs, "--endpoint", `unix://${sensor.path}`, "--agent-id", "cline-it", "--cline-version", info.version], { env: h.env });
    const captureDir = info.flavor === "legacy" ? join(h.home, "capture-hooks") : join(h.home, ".cline", "hooks");
    const capture = captureHooks(captureDir);

    const r = await runCline(info, h, { prompt: "PROMPT-MARK-1 do it", hooksDir: info.flavor === "legacy" ? captureDir : undefined });
    expect(r.code, r.out.slice(-2000)).toBe(0);
    expect(readFileSync(join(h.proj, FILE_NAME), "utf8").trim()).toBe(FILE_CONTENT);

    // Recent 3.x releases end a task with submit_and_exit; the legacy core runs no hook for attempt_completion.
    const submits = info.flavor === "sdk" && provider.seen.some((x: { tools: string[] }) => x.tools.includes("submit_and_exit"));
    const tools = info.flavor === "legacy" ? ["execute_command", "write_to_file"] : ["run_commands", "editor", ...(submits ? ["submit_and_exit"] : [])];
    // Some releases exit without waiting for the last PostToolUse hook.
    for (let i = 0; i < 40 && sensor.lines.length < tools.length * 2; i++) await new Promise((res) => setTimeout(res, 250));
    const events = sensor.lines.map((l) => JSON.parse(l) as { kind: string; agent: { id: string }; data: Record<string, any> });
    // In Cline's order: some releases do not wait for PostToolUse hooks.
    const byIteration = (a: { data: Record<string, any> }, b: { data: Record<string, any> }) => (a.data.iteration ?? 0) - (b.data.iteration ?? 0);
    const calls = events.filter((e) => e.kind === "mcp.call").sort(byIteration);
    const results = events.filter((e) => e.kind === "mcp.result").sort(byIteration);
    expect(calls.map((e) => e.data.tool)).toEqual(tools);
    expect(results.map((e) => e.data.status)).toEqual(tools.map(() => "ok"));
    expect(events.every((e) => e.agent.id === "cline-it" && e.data.server === "cline:local" && e.data.via.name === "cline")).toBe(true);

    const posts = readJsonl(capture)
      .filter((p: any) => ["tool_result", "PostToolUse"].includes(p.hookName))
      .sort((a: any, b: any) => (a.iteration ?? 0) - (b.iteration ?? 0));
    const firstArgs = posts[0].tool_result ? posts[0].tool_result.input : posts[0].postToolUse.parameters;
    expect(calls[0]!.data.args_sha256).toBe(contentSha256(firstArgs));

    const raw = sensor.lines.join("\n");
    for (const secret of [SHELL_OUT, SHELL_CMD, FILE_NAME, FILE_CONTENT, "PROMPT-MARK-1", h.home]) expect(raw).not.toContain(secret);
  });
});
