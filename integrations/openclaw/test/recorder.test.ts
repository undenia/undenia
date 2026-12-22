// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";

import { buildTransport, Recorder } from "../src/recorder.js";
import { CaptureTransport } from "./helpers.js";

const a = { id: "a", name: "A" };
const b = { id: "b", name: "B" };
const c = { id: "c", name: "C" };

describe("Recorder", () => {
  it("keeps one client per agent and evicts the least recently used", async () => {
    const transport = new CaptureTransport();
    const r = new Recorder({ transport, maxClients: 2, flushIntervalMs: 5 });
    r.emit(a, "mcp.call", { n: 1 });
    r.emit(b, "mcp.call", { n: 2 });
    r.emit(a, "mcp.call", { n: 3 }); // a is now the most recent
    r.emit(c, "mcp.call", { n: 4 }); // evicts b, which still flushes
    expect(await r.close()).toBe(true);
    expect(transport.events.map((e) => [e.agent.id, e.data.n]).sort()).toEqual([["a", 1], ["a", 3], ["b", 2], ["c", 4]]);
    expect(r.stats).toMatchObject({ queued: 4, sent: 4, dropped: 0 });
    expect(await r.close()).toBe(true); // idempotent
  });

  it("refuses events after close and counts them", async () => {
    const r = new Recorder({ transport: new CaptureTransport() });
    await r.close();
    expect(r.emit(a, "mcp.call", {})).toBe(false);
    expect(await r.sendNow(a, "mcp.call", {}, 100)).toBe(false);
    expect(r.stats.dropped).toBe(2);
  });

  it("emit reports a programming error instead of throwing", () => {
    const errors: string[] = [];
    const r = new Recorder({ transport: new CaptureTransport(), onError: (m) => errors.push(m) });
    expect(r.emit(a, "", {})).toBe(false);
    expect(r.emit(a, "mcp.call", { f: () => 1 })).toBe(false);
    expect(errors).toHaveLength(2);
    expect(r.stats.errors).toBe(2);
  });

  it("sendNow refuses an event over 1 MiB", async () => {
    const r = new Recorder({ transport: new CaptureTransport() });
    const big = Object.fromEntries(Array.from({ length: 40 }, (_, i) => [`k${i}`, "x".repeat(60_000)]));
    expect(await r.sendNow(a, "mcp.call", big, 100)).toBe(false);
    expect(r.stats).toMatchObject({ strictFailed: 1, dropped: 1 });
    expect(await r.sendNow(a, "", {}, 100)).toBe(false);
    expect(r.stats).toMatchObject({ strictFailed: 2, dropped: 2, lastError: "strict  not sent: RangeError" });
  });

  it("sendNow reports transports that throw non-transport errors", async () => {
    const transport = new CaptureTransport();
    transport.failWith = new TypeError("weird");
    const errors: string[] = [];
    const r = new Recorder({ transport, onError: (m) => errors.push(m) });
    expect(await r.sendNow(a, "mcp.call", {}, 100)).toBe(false);
    expect(errors.at(-1)).toBe("strict mcp.call not accepted: sendNow: transport failed: TypeError");
  });

  it("sendNow goes through the SDK client of the agent and is bounded by the timeout", async () => {
    const transport = new CaptureTransport();
    const r = new Recorder({ transport });
    expect(await r.sendNow(a, "mcp.call", { tool: "t", args: { x: 1 } }, 500)).toBe(true);
    expect(transport.events[0]).toMatchObject({ kind: "mcp.call", agent: { id: "a", name: "A" }, data: { tool: "t" } });
    expect(transport.events[0]!.data).toHaveProperty("args_sha256");
    expect(r.stats).toMatchObject({ sent: 1, strictAccepted: 1, dropped: 0 });
    transport.delayMs = 1000;
    const errors: string[] = [];
    const slow = new Recorder({ transport, onError: (m) => errors.push(m) });
    const started = performance.now();
    expect(await slow.sendNow(a, "mcp.call", {}, 50)).toBe(false);
    expect(performance.now() - started).toBeLessThan(900);
    expect(errors.at(-1)).toBe("strict mcp.call not accepted: sendNow: not accepted within 50 ms");
    expect(slow.stats).toMatchObject({ strictFailed: 1, dropped: 1 });
    await r.close();
  });

  it("kick sends right away and pending tells whether anything is queued", async () => {
    const transport = new CaptureTransport();
    transport.delayMs = 20;
    const r = new Recorder({ transport, flushIntervalMs: 60_000 });
    r.emit(a, "mcp.call", {});
    expect(r.pending).toBe(true);
    r.kick();
    r.kick();
    await r.flush(2000);
    expect(r.pending).toBe(false);
    expect(transport.events).toHaveLength(1);
    await r.close();
  });

  it("builds transports from the endpoint or the environment", () => {
    const sock = buildTransport({ endpoint: "unix:///tmp/x.sock" });
    expect(sock.constructor.name).toBe("UnixSocketTransport");
    const env = buildTransport({ env: { UNDENIA_ENDPOINT: "https://gw.example.com", UNDENIA_TOKEN: "t" }, timeoutMs: 1000 });
    expect(env.constructor.name).toBe("HttpsTransport");
    expect(buildTransport({ env: {} }).constructor.name).toMatch(/UnixSocketTransport|NamedPipeTransport/);
    expect(() => buildTransport({ endpoint: "ftp://x" })).toThrow(RangeError);
  });
});
