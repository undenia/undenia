// SPDX-License-Identifier: Apache-2.0
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { Readable } from "node:stream";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  addDropped,
  ALLOW,
  defaultClient,
  DROPPED_FILE,
  FilePendingCalls,
  LOG_FILE,
  PENDING_FILE,
  readStdin,
  runHook,
  takeDropped,
  writeLog,
} from "../src/hook.js";
import { DEFAULT_CONFIG } from "../src/config.js";
import { legacy, MemoryTransport, memoryFactory, sdkPost, sdkPre, tempDir } from "./helpers.js";

const here = dirname(fileURLToPath(import.meta.url));
const cliJs = join(here, "..", "dist", "cli.js");

function setup(config: Record<string, unknown> = {}) {
  const dir = tempDir();
  const state = join(dir, "state");
  const configPath = join(dir, "cline-hooks.json");
  writeFileSync(configPath, JSON.stringify({ state_dir: state, timeout_ms: 300, ...config }));
  const transport = new MemoryTransport();
  return { dir, state, configPath, transport, clientFactory: memoryFactory(transport) };
}

describe("runHook", () => {
  it("declares a post payload and prints the allow line", async () => {
    const s = setup({ agent_id: "cline-test" });
    const outcome = await runHook({ input: JSON.stringify(sdkPost()), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(outcome).toMatchObject({ declared: 2, sent: 2, dropped: 0, output: ALLOW });
    expect(s.transport.events.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    expect(s.transport.events[0]!.agent.id).toBe("cline-test");
    expect(s.transport.events[0]!.data.source).toBeUndefined();
  });

  it("does nothing for hooks it does not handle, and for pre payloads in post mode", async () => {
    const s = setup();
    for (const payload of [{ hookName: "agent_start" }, sdkPre()]) {
      const outcome = await runHook({ input: JSON.stringify(payload), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
      expect(outcome).toMatchObject({ declared: 0, output: ALLOW });
    }
    expect(s.transport.calls).toBe(0);
  });

  it("works without a configuration file (defaults)", async () => {
    const transport = new MemoryTransport();
    const dir = tempDir();
    const outcome = await runHook({ input: Buffer.from(JSON.stringify(sdkPost())), env: { XDG_STATE_HOME: dir }, clientFactory: memoryFactory(transport) });
    expect(outcome.sent).toBe(2);
    expect(transport.events[0]!.agent.id).toBe("cline");
  });

  it("logs bad payloads without content and still allows", async () => {
    const s = setup();
    for (const input of ["{not json SECRET-PAYLOAD", null]) {
      const outcome = await runHook({ input, configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
      expect(outcome.output).toBe(ALLOW);
      expect(outcome.error).toMatch(/SyntaxError|RangeError/);
    }
    const log = readFileSync(join(s.state, LOG_FILE), "utf8");
    expect(log).not.toContain("SECRET-PAYLOAD");
    expect(log.trim().split("\n")).toHaveLength(2);
  });

  it("logs a broken configuration and allows", async () => {
    const dir = tempDir();
    const configPath = join(dir, "c.json");
    writeFileSync(configPath, "{oops");
    const outcome = await runHook({ input: JSON.stringify(sdkPost()), configPath, env: { XDG_STATE_HOME: dir }, clientFactory: memoryFactory(new MemoryTransport()) });
    expect(outcome).toMatchObject({ error: "ConfigError", output: ALLOW });
    expect(readFileSync(join(dir, "undenia", LOG_FILE), "utf8")).toContain("ConfigError");
  });

  it("counts lost events and declares the count with the next ones", async () => {
    const s = setup();
    s.transport.fail = new Error("down");
    const lost = await runHook({ input: JSON.stringify(sdkPost()), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(lost).toMatchObject({ declared: 2, sent: 0, dropped: 2, output: ALLOW });
    const log = readFileSync(join(s.state, LOG_FILE), "utf8");
    expect(log).toContain('"dropped":2');
    expect(log).toContain('"tool":"run_commands"');
    expect(log).not.toContain("echo hi");
    s.transport.fail = null;
    const next = await runHook({ input: JSON.stringify(sdkPost()), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(next.sent).toBe(2);
    expect(s.transport.events.every((e) => e.data.connector_dropped === 2)).toBe(true);
    expect(existsSync(join(s.state, DROPPED_FILE))).toBe(false);
  });

  it("keeps the count when the client cannot be built", async () => {
    const s = setup();
    addDropped(join(s.state, DROPPED_FILE), 3);
    const outcome = await runHook({
      input: JSON.stringify(sdkPost()),
      configPath: s.configPath,
      env: {},
      clientFactory: () => {
        throw new RangeError("bad endpoint");
      },
    });
    expect(outcome).toMatchObject({ error: "RangeError", dropped: 2, output: ALLOW });
    expect(takeDropped(join(s.state, DROPPED_FILE))).toBe(5);
  });

  it("is bounded by the timeout when Undenia is slow", async () => {
    const s = setup({ timeout_ms: 200 });
    s.transport.delayMs = 5000;
    const start = Date.now();
    const outcome = await runHook({ input: JSON.stringify(sdkPost()), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(Date.now() - start).toBeLessThan(2000);
    expect(outcome.output).toBe(ALLOW);
    expect(outcome.dropped).toBe(2);
  });

  it("strict mode: allows when the call is accepted, cancels when it is not", async () => {
    const s = setup({ strict: true });
    const ok = await runHook({ input: JSON.stringify(sdkPre()), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(ok).toMatchObject({ sent: 1, output: ALLOW });
    expect(s.transport.events[0]!.data.declared_before_call).toBe(true);
    s.transport.fail = new Error("down");
    const refused = await runHook({ input: JSON.stringify(sdkPre()), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(JSON.parse(refused.output)).toMatchObject({ cancel: true });
    expect(readFileSync(join(s.state, LOG_FILE), "utf8")).toContain('"strict":"cancelled"');
    // The post hook never cancels.
    const post = await runHook({ input: JSON.stringify(sdkPost()), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(post.output).toBe(ALLOW);
  });

  it("strict mode: a broken pre hook cancels, a broken post hook does not", async () => {
    const s = setup({ strict: true });
    const factory = () => {
      throw new Error("no client");
    };
    const pre = await runHook({ input: JSON.stringify(sdkPre()), configPath: s.configPath, env: {}, clientFactory: factory });
    expect(JSON.parse(pre.output).cancel).toBe(true);
    const post = await runHook({ input: JSON.stringify(sdkPost()), configPath: s.configPath, env: {}, clientFactory: factory });
    expect(post.output).toBe(ALLOW);
  });

  it("pairs legacy pre and post through the pending file", async () => {
    const s = setup({ mode: "pre-and-post" });
    await runHook({ input: JSON.stringify(legacy("PreToolUse")), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    expect(existsSync(join(s.state, PENDING_FILE))).toBe(true);
    await runHook({ input: JSON.stringify(legacy("PostToolUse")), configPath: s.configPath, env: {}, clientFactory: s.clientFactory });
    const [call, result] = s.transport.events;
    expect(call!.data.call_id).toBe(result!.data.call_id);
    expect(JSON.parse(readFileSync(join(s.state, PENDING_FILE), "utf8"))).toEqual([]);
  });
});

describe("state files", () => {
  it("rotates the log past 1 MiB and never throws", () => {
    const dir = tempDir();
    const log = join(dir, "x", LOG_FILE);
    mkdirSync(dirname(log), { recursive: true });
    writeFileSync(log, "x".repeat(1024 * 1024 + 10));
    writeLog(log, { error: "E" });
    expect(existsSync(`${log}.1`)).toBe(true);
    expect(readFileSync(log, "utf8")).toContain('"error":"E"');
    writeLog(join(log, "not-a-dir", "f"), { error: "E" });
  });

  it("adds and takes the dropped count", () => {
    const dir = tempDir();
    const file = join(dir, DROPPED_FILE);
    expect(takeDropped(file)).toBe(0);
    addDropped(file, 0);
    expect(existsSync(file)).toBe(false);
    addDropped(file, 2);
    addDropped(file, 3);
    writeFileSync(file, `${readFileSync(file, "utf8")}junk\n`);
    expect(takeDropped(file)).toBe(5);
    expect(takeDropped(file)).toBe(0);
    addDropped(join(file, "sub", "f"), 1);
  });

  it("pending calls: bounded, ignores a corrupt file", () => {
    const dir = tempDir();
    const file = join(dir, PENDING_FILE);
    const p = new FilePendingCalls(file);
    expect(p.take("k")).toBeUndefined();
    for (let i = 0; i < 300; i++) p.put(`k${i}`, `id${i}`);
    expect(JSON.parse(readFileSync(file, "utf8"))).toHaveLength(256);
    expect(p.take("k299")).toBe("id299");
    writeFileSync(file, "{corrupt");
    expect(p.take("k1")).toBeUndefined();
    writeFileSync(file, JSON.stringify({ not: "a list" }));
    expect(p.take("k1")).toBeUndefined();
    new FilePendingCalls(join(file, "x", "y")).put("a", "b");
  });
});

describe("readStdin", () => {
  it("reads everything, or null past the limit", async () => {
    expect((await readStdin(Readable.from([Buffer.from("ab"), "cd"])))!.toString()).toBe("abcd");
    expect(await readStdin(Readable.from([Buffer.from("abcdef")]), 3)).toBeNull();
  });
});

describe("defaultClient", () => {
  it("builds an SDK client from the configuration and the environment", async () => {
    const dir = tempDir();
    const token = join(dir, "t");
    writeFileSync(token, "tok", { mode: 0o600 });
    const client = defaultClient({ ...DEFAULT_CONFIG, endpoint: "https://localhost:1", tokenFile: token }, { UNDENIA_CLINE_AGENT_ID: "override" });
    expect(client.agent.id).toBe("override");
    await client.close(10);
    const other = defaultClient(DEFAULT_CONFIG, { UNDENIA_ENDPOINT: "unix:///nonexistent.sock" });
    expect(other.agent.id).toBe("cline");
    await other.close(10);
  });
});

describe.skipIf(!existsSync(cliJs))("the hook process (dist/cli.js)", () => {
  it("exits 0 and prints only the control line, even with Undenia down", () => {
    const dir = tempDir();
    const configPath = join(dir, "c.json");
    writeFileSync(configPath, JSON.stringify({ endpoint: "https://localhost:9", timeout_ms: 300, state_dir: dir }));
    const start = Date.now();
    const r = spawnSync(process.execPath, [cliJs, "hook", "--config", configPath], { input: JSON.stringify(sdkPost()), encoding: "utf8", env: { PATH: process.env.PATH } });
    expect(r.status).toBe(0);
    expect(r.stdout).toBe(`${ALLOW}\n`);
    expect(Date.now() - start).toBeLessThan(5000);
    expect(readFileSync(join(dir, LOG_FILE), "utf8")).toContain('"dropped":2');
  });

  it("reads the payload from --input-file (the PowerShell hook) and survives garbage", () => {
    const dir = tempDir();
    const input = join(dir, "payload.json");
    writeFileSync(input, "garbage");
    const r = spawnSync(process.execPath, [cliJs, "hook", "--input-file", input], { encoding: "utf8", env: { PATH: process.env.PATH, XDG_STATE_HOME: dir } });
    expect([r.status, r.stdout]).toEqual([0, `${ALLOW}\n`]);
    const missing = spawnSync(process.execPath, [cliJs, "hook", "--input-file", join(dir, "none")], { encoding: "utf8", env: { PATH: process.env.PATH, XDG_STATE_HOME: dir } });
    expect([missing.status, missing.stdout]).toEqual([0, `${ALLOW}\n`]);
  });
});
