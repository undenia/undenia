// SPDX-License-Identifier: Apache-2.0
// A failure of Undenia never breaks or slows OpenClaw in the default mode.
import { describe, expect, it } from "vitest";

import { CaptureTransport, connect, fixture, unreachable } from "./helpers.js";

const toolEvent = { toolName: "exec", params: { command: "ls" }, runId: "r", toolCallId: "c" };

describe("failure isolation (default mode)", () => {
  it("Undenia unreachable: every hook returns normally and errors are counted", async () => {
    const transport = new CaptureTransport();
    transport.failWith = unreachable();
    const errors: string[] = [];
    const { api, handle } = connect({}, { transport, onError: (m) => errors.push(m) });
    for (const h of fixture("2026.12.17", "ok").hooks) {
      const result = api.hooks(h.hook).map((r) => r.handler(structuredClone(h.event), h.ctx));
      expect(result.every((r) => r === undefined)).toBe(true);
    }
    await handle.close(2000);
    const stats = handle.recorder!.stats;
    expect(stats.errors).toBeGreaterThan(0);
    expect(stats.sent).toBe(0);
    expect(errors[0]).toContain("ECONNREFUSED");
  });

  it("a hanging Undenia does not delay tool calls", async () => {
    const transport = new CaptureTransport();
    transport.hang = true;
    const { api, handle } = connect({}, { transport });
    const t0 = performance.now();
    for (let i = 0; i < 200; i++) {
      expect(api.hooks("before_tool_call")[0]!.handler({ ...toolEvent, toolCallId: `c${i}` }, {})).toBeUndefined();
      api.hooks("after_tool_call")[0]!.handler({ ...toolEvent, toolCallId: `c${i}`, result: "x".repeat(1000) }, {});
    }
    const perCall = (performance.now() - t0) / 400;
    expect(perCall).toBeLessThan(5); // milliseconds, generous for slow CI machines
    void handle.close(10);
  });

  it("a full queue drops the newest events, counts them, and says so in later events", async () => {
    const transport = new CaptureTransport();
    transport.hang = true;
    const { api, handle } = connect({ queueSize: 2 }, { transport, flushIntervalMs: 60_000 });
    for (let i = 0; i < 5; i++) api.hooks("before_tool_call")[0]!.handler({ ...toolEvent, toolCallId: `c${i}` }, {});
    expect(handle.recorder!.stats.dropped).toBe(3);
    void handle.close(10);

    // Once Undenia answers again, the count is chained in the next events.
    const ok = new CaptureTransport();
    const second = connect({ queueSize: 1 }, { transport: ok, flushIntervalMs: 60_000 });
    second.api.hooks("before_tool_call")[0]!.handler({ ...toolEvent, toolCallId: "a" }, {});
    second.api.hooks("before_tool_call")[0]!.handler({ ...toolEvent, toolCallId: "b" }, {}); // dropped
    await second.handle.recorder!.flush();
    second.api.hooks("before_tool_call")[0]!.handler({ ...toolEvent, toolCallId: "c" }, {});
    await second.handle.close();
    expect(ok.events.map((e) => [e.data.call_id, e.data.connector_dropped])).toEqual([
      ["a", undefined],
      ["c", 1],
    ]);
  });

  it("strange payloads never throw into OpenClaw", async () => {
    const errors: string[] = [];
    const { api, handle } = connect({}, { onError: (m) => errors.push(m) });
    const cyclic: Record<string, unknown> = { a: 1 };
    cyclic.self = cyclic;
    const throwing = Object.defineProperty({}, "toolName", { get: () => { throw new Error("boom"); } });
    const cases: [string, unknown, unknown][] = [
      ["llm_input", null, null],
      ["llm_input", { historyMessages: [cyclic], prompt: 42 }, {}],
      ["llm_output", { lastAssistant: cyclic, usage: "lots" }, undefined],
      ["before_tool_call", throwing, {}],
      ["before_tool_call", { toolName: "x", params: cyclic }, null],
      ["after_tool_call", { toolName: "x", result: () => 1, error: 404 }, {}],
      ["after_tool_call", undefined, undefined],
    ];
    for (const [hook, event, ctx] of cases) {
      for (const r of api.registrations.filter((x) => x.hook === hook)) {
        expect(() => r.handler(event, ctx)).not.toThrow();
      }
    }
    await handle.close();
    expect(handle.recorder!.stats.errors).toBeGreaterThan(0);
    expect(errors.some((m) => m.includes("not recorded"))).toBe(true);
  });

  it("a throwing onError callback is harmless", async () => {
    const transport = new CaptureTransport();
    transport.failWith = new Error("socket gone");
    const { api, handle } = connect({}, {
      transport,
      onError: () => {
        throw new Error("callback bug");
      },
    });
    expect(() => api.hooks("before_tool_call")[0]!.handler(toolEvent, {})).not.toThrow();
    await handle.close(500);
    expect(handle.recorder!.stats.lastError).toContain("transport failed");
  });

  it("a throwing logger is harmless", async () => {
    const transport = new CaptureTransport();
    transport.failWith = unreachable();
    const { api, handle } = connect({}, { transport });
    (api.logger as { warn: unknown }).warn = () => {
      throw new Error("logger bug");
    };
    api.hooks("before_tool_call")[0]!.handler(toolEvent, {});
    await expect(handle.close(500)).resolves.toBe(false);
  });

  it("replaying a run against a dead endpoint leaves the run's own results untouched", async () => {
    const transport = new CaptureTransport();
    transport.failWith = unreachable();
    const { api, handle } = connect({}, { transport });
    const f = fixture("2026.12.17", "ok");
    const before = JSON.stringify(f.hooks);
    for (const h of f.hooks) await api.fire(h.hook, h.event, h.ctx); // the captured objects themselves
    expect(JSON.stringify(f.hooks)).toBe(before); // OpenClaw's payloads are never mutated
    await handle.close(500);
  });
});
