// SPDX-License-Identifier: Apache-2.0
// The plugin inside a real OpenClaw: `openclaw agent exec` (embedded runtime,
// headless) with a fake OpenAI-compatible provider and a fake Undenia sensor.
// No network, no API key.
//
//   OPENCLAW_BIN=/path/to/node_modules/.bin/openclaw pnpm build && pnpm test:integration
import { existsSync } from "node:fs";
import { join } from "node:path";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { BLOCK_REASON } from "../../src/plugin.js";
import { ANSWER, cleanup, FakeProvider, FakeSensor, runOpenClaw, workDir } from "./harness.js";

const BIN = process.env.OPENCLAW_BIN;
const PROMPT = "PROMPT-MARK-7731 summarise the payroll of alice";
const LEAKS = ["PROMPT-MARK-7731", "payroll", "alice", "FILE-MARK-3317", "ANSWER-MARK-5521", "WRITTEN-MARK-8804", "upstream exploded"];

describe.skipIf(!BIN)("plugin in a real OpenClaw", () => {
  const work = workDir();
  const provider = new FakeProvider();
  const sensor = new FakeSensor(join(work, "sensor.sock"));
  const endpoint = `unix://${sensor.path}`;
  const deadEndpoint = `unix://${join(work, "nobody.sock")}`;
  const run = (pluginConfig: Record<string, unknown>, message: string, extra: { allowConversationAccess?: boolean } = {}) =>
    runOpenClaw({ bin: BIN!, work, providerPort: provider.port, pluginConfig, message, ...extra });
  const take = async (): Promise<any[]> => {
    await new Promise((r) => setTimeout(r, 300)); // the sensor reads the last batch after the process exits
    return sensor.lines.splice(0).map((l) => JSON.parse(l));
  };

  beforeAll(async () => {
    expect(existsSync(join(import.meta.dirname, "../../dist/index.js")), "run pnpm build first").toBe(true);
    await provider.start();
    await sensor.start();
  });
  afterAll(async () => {
    await provider.stop();
    await sensor.stop();
    cleanup(work);
  });

  it("records a model call with a tool call, and nothing in clear", async () => {
    const r = await run({ endpoint }, `${PROMPT} DO:read:note.txt`);
    if (process.env.DEBUG_IT) console.log(r.stderr);
    expect(r.code, r.stderr).toBe(0);
    expect(r.json.final).toBe(ANSWER);
    const events = (await take());
    expect(events.map((e) => e.kind)).toEqual(["llm.request", "mcp.call", "mcp.result", "llm.response"]);
    const [req, call, result, res] = events;
    for (const e of events) {
      expect(e.type).toBe("declared");
      expect(e.agent.id).toBe("main");
      expect(e.data.via.name).toBe("openclaw");
      expect(e.data.via.version).toMatch(/^\d{4}\.\d+\.\d+/);
      expect(e.data).not.toHaveProperty("source");
    }
    expect(req.data).toMatchObject({ provider: "fake", model: "fake-model" });
    expect(res.data.request_id).toBe(req.data.request_id);
    expect(res.data.tokens_out).toBeGreaterThan(0);
    expect(call.data).toMatchObject({ server: "openclaw:local", tool: "read", call_id: "call_it_1" });
    expect(result.data.call_id).toBe("call_it_1");
    expect(result.data.args_sha256).toBe(call.data.args_sha256);
    const raw = JSON.stringify(events);
    for (const leak of LEAKS) expect(raw).not.toContain(leak);
  });

  it("records a failing provider as responses with an error type and code", async () => {
    const r = await run({ endpoint }, `${PROMPT} DO:fail`);
    expect(r.json?.ok).not.toBe(true);
    const events = (await take());
    const responses = events.filter((e) => e.kind === "llm.response");
    expect(responses.length).toBeGreaterThan(0);
    for (const e of responses) expect(e.data).toMatchObject({ error: "server_error", error_code: "500" });
    expect(JSON.stringify(events)).not.toContain("upstream exploded");
  });

  it("default mode: OpenClaw works the same when Undenia is down", async () => {
    const r = await run({ endpoint: deadEndpoint }, "DO:write:out.txt");
    expect(r.code, r.stderr).toBe(0);
    expect(r.json.final).toBe(ANSWER);
    expect(existsSync(join(r.workspace, "out.txt"))).toBe(true);
    expect((await take())).toEqual([]);
  });

  it("strict mode: the tool runs when the declaration is accepted", async () => {
    const r = await run({ endpoint, strict: true }, "DO:write:out.txt");
    expect(r.code, r.stderr).toBe(0);
    expect(existsSync(join(r.workspace, "out.txt"))).toBe(true);
    const kinds = (await take()).map((e) => e.kind);
    expect(kinds).toContain("mcp.call");
    expect(kinds.indexOf("mcp.call")).toBeLessThan(kinds.indexOf("mcp.result"));
  });

  it("strict mode: the tool is blocked when Undenia is down", async () => {
    const before = provider.requests.length;
    const r = await run({ endpoint: deadEndpoint, strict: true, strictTimeoutMs: 500 }, "DO:write:out.txt");
    expect(existsSync(join(r.workspace, "out.txt"))).toBe(false);
    const sentBack = provider.requests.slice(before).flatMap((q) => q.messages.filter((m) => m.role === "tool"));
    expect(JSON.stringify(sentBack)).toContain("could not be recorded as evidence");
    expect(BLOCK_REASON).toContain("could not be recorded as evidence");
  });

  it("without conversation access, tool calls are still recorded", async () => {
    const r = await run({ endpoint }, "DO:read:note.txt", { allowConversationAccess: false });
    expect(r.code, r.stderr).toBe(0);
    const kinds = (await take()).map((e) => e.kind);
    expect(kinds).toContain("mcp.call");
    expect(kinds).toContain("mcp.result");
  });
});
