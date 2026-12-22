// SPDX-License-Identifier: Apache-2.0
// Failure isolation, strict mode and edge cases of the connector.
import { createServer, type Server } from "node:net";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import type { Transport } from "@undenia/sdk";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Connector, createConnector, StrictModeError } from "../src/core.js";
import { MemoryTransport } from "./helpers.js";

type AnyHooks = Record<string, (i?: any, o?: any) => Promise<void>>;

function setup(options: ConstructorParameters<typeof Connector>[0] = {}) {
  const transport = (options.transport as MemoryTransport | undefined) ?? new MemoryTransport();
  const errors: string[] = [];
  const connector = new Connector({ flushIntervalMs: 5, onError: (m) => errors.push(m), ...options, transport }, {}, {});
  return { connector, transport, errors, hooks: connector.hooks() as unknown as AnyHooks };
}

const before = (callID = "c1", args: unknown = { command: "ls" }) => [{ tool: "bash", sessionID: "s1", callID }, { args }] as const;
const after = (callID = "c1", output: unknown = { title: "t", output: "o", metadata: {} }) =>
  [{ tool: "bash", sessionID: "s1", callID, args: { command: "ls" } }, output] as const;

const servers: Server[] = [];
afterEach(async () => {
  await Promise.all(servers.splice(0).map((s) => new Promise((r) => s.close(r))));
});

describe("failure isolation (default mode)", () => {
  it("a failing transport never reaches OpenCode; errors are counted and reported", async () => {
    const transport = new MemoryTransport();
    transport.fail = new Error("down");
    const { connector, hooks, errors } = setup({ transport });
    await expect(hooks["tool.execute.before"]!(...before())).resolves.toBeUndefined();
    await expect(hooks["tool.execute.after"]!(...after())).resolves.toBeUndefined();
    await connector.flush(500);
    expect(errors.length).toBeGreaterThan(0);
    expect(errors.join(" ")).not.toContain("ls");
  });

  it("a hanging transport does not slow hooks down", async () => {
    const hanging: Transport = { send: () => new Promise(() => undefined) };
    const { hooks } = setup({ transport: hanging });
    const t0 = performance.now();
    for (let i = 0; i < 200; i++) {
      await hooks["tool.execute.before"]!(...before(`c${i}`));
      await hooks["tool.execute.after"]!(...after(`c${i}`));
    }
    expect(performance.now() - t0).toBeLessThan(1000);
  });

  it("a full queue drops events and the count is chained as connector_dropped", async () => {
    const transport = new MemoryTransport();
    transport.delayMs = 50;
    const { connector, hooks } = setup({ transport, queueSize: 2 });
    for (let i = 0; i < 6; i++) await hooks["tool.execute.before"]!(...before(`c${i}`));
    await connector.flush(2000);
    transport.delayMs = 0;
    await hooks["tool.execute.before"]!(...before("late"));
    await connector.flush(2000);
    const late = transport.events.find((e) => e.data.call_id === "late")!;
    expect(late.data.connector_dropped).toBeGreaterThan(0);
    expect(connector.stats.dropped).toBe(late.data.connector_dropped);
  });

  it("hooks survive malformed payloads", async () => {
    const { connector, hooks, errors } = setup();
    await hooks["tool.execute.before"]!({ tool: "bash", sessionID: "s", callID: "c" }, { args: { f: () => 1 } });
    await hooks["tool.execute.after"]!({ tool: "bash", sessionID: "s", callID: "x" }, null);
    await hooks.event!({ event: null });
    await hooks.event!({ event: { type: "session.created", properties: null } });
    await hooks.event!({ event: { type: "session.created", properties: { info: null } } });
    await hooks.event!({ event: { type: "session.created", properties: { info: { version: 3 } } } });
    await hooks.event!({ event: { type: "message.updated", properties: { info: null } } });
    await hooks.event!({ event: { type: "message.updated", properties: { info: { role: "assistant", sessionID: "s" } } } });
    await hooks.event!({ event: { type: "message.updated", properties: { info: { role: "user", sessionID: "s", mode: "plan" } } } });
    await hooks.event!({ event: { type: "permission.replied", properties: { sessionID: "s", requestID: "unknown", reply: "once" } } });
    await hooks.config!(null);
    await hooks.config!({ mcp: null });
    await hooks["chat.message"]!({ sessionID: "s" }, {});
    await hooks["chat.message"]!({ sessionID: "s" }, { message: { agent: "plan" } });
    await hooks["chat.params"]!({ sessionID: "s", agent: "title" }, {});
    await hooks["permission.ask"]!(null, { status: "ask" });
    await connector.flush(500);
    expect(errors.some((e) => e.startsWith("tool.execute.before"))).toBe(true);
    expect(connector.stats.errors).toBeGreaterThan(0);
  });

  it("an onError callback that throws is ignored", async () => {
    const transport = new MemoryTransport();
    transport.fail = new Error("down");
    const connector = new Connector({ transport, flushIntervalMs: 5, onError: () => { throw new Error("cb"); } }, {}, {});
    const hooks = connector.hooks() as unknown as AnyHooks;
    await hooks["tool.execute.before"]!({ tool: "bash", sessionID: "s", callID: "c" }, { args: { f: () => 1 } });
    await hooks["tool.execute.before"]!(...before());
    await connector.flush(300);
    expect(connector.stats.errors).toBeGreaterThan(0);
  });

  it("an emit that throws inside the SDK is counted as dropped", async () => {
    const { connector, hooks } = setup();
    await hooks["tool.execute.before"]!(...before("c0"));
    const client = (connector as any).clients.values().next().value;
    vi.spyOn(client, "emit").mockImplementation(() => {
      throw new RangeError("boom");
    });
    await hooks["tool.execute.after"]!(...after("c0"));
    expect(connector.stats.dropped).toBe(1);
  });

  it("flush and close never throw", async () => {
    const { connector, hooks } = setup();
    await hooks["tool.execute.before"]!(...before());
    const client = (connector as any).clients.values().next().value;
    vi.spyOn(client, "flush").mockRejectedValue(new Error("x"));
    vi.spyOn(client, "close").mockRejectedValue(new Error("x"));
    await expect(connector.flush()).resolves.toBe(false);
    await expect(connector.close()).resolves.toBe(false);
  });

  it("dispose closes the clients", async () => {
    const { connector, hooks, transport } = setup();
    await hooks["tool.execute.before"]!(...before());
    await hooks.dispose!();
    expect(transport.events).toHaveLength(1);
    expect(await connector.close()).toBe(true);
  });

  it("session.idle flushes", async () => {
    const transport = new MemoryTransport();
    const connector = new Connector({ transport, flushIntervalMs: 60_000 }, {}, {});
    const hooks = connector.hooks() as unknown as AnyHooks;
    await hooks["tool.execute.before"]!(...before());
    expect(transport.events).toHaveLength(0);
    await hooks.event!({ event: { type: "session.idle", properties: { sessionID: "s1" } } });
    await new Promise((r) => setTimeout(r, 50));
    expect(transport.events).toHaveLength(1);
  });
});

describe("deduplication and ordering", () => {
  it("after hook and completed part: one result", async () => {
    const { connector, hooks, transport } = setup();
    await hooks["tool.execute.before"]!(...before());
    const part = { type: "tool", tool: "bash", callID: "c1", sessionID: "s1", state: { status: "completed", input: {}, output: "o" } };
    await hooks.event!({ event: { type: "message.part.updated", properties: { part } } });
    await hooks["tool.execute.after"]!(...after());
    await hooks.event!({ event: { type: "message.part.updated", properties: { part } } });
    await hooks["tool.execute.after"]!(...after());
    await connector.flush();
    expect(transport.events.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
  });

  it("a call that bypassed tool.execute.before is declared from its part, marked as such", async () => {
    const { connector, hooks, transport } = setup();
    const part = {
      type: "tool",
      tool: "glob",
      callID: "b1",
      sessionID: "s1",
      state: { status: "completed", input: { pattern: "*.ts" }, output: "a.ts", time: { start: 1797947537894, end: 1797947537994 } },
    };
    await hooks.event!({ event: { type: "message.part.updated", properties: { part } } });
    await connector.flush();
    expect(transport.events.map((e) => [e.kind, e.data.declared_from])).toEqual([
      ["mcp.call", "event"],
      ["mcp.result", "event"],
    ]);
    expect(connector.stats.fromEvents).toBe(2);
  });

  it("after without before still declares a result, hashing the args it is given", async () => {
    const { connector, hooks, transport } = setup();
    await hooks["tool.execute.after"]!(...after("lonely"));
    await hooks["tool.execute.after"]!({ tool: "bash", sessionID: "s1", callID: "noargs" }, { output: "o" });
    await connector.flush();
    expect(transport.events.map((e) => e.kind)).toEqual(["mcp.result", "mcp.result"]);
  });

  it("permission asked twice (hook and event) is requested once", async () => {
    const { connector, hooks, transport } = setup();
    const p = { id: "per_1", sessionID: "s1", type: "bash", pattern: "ls", title: "ls" };
    await hooks["permission.ask"]!(p, { status: "ask" });
    await hooks.event!({ event: { type: "permission.updated", properties: p } });
    await hooks.event!({ event: { type: "permission.replied", properties: { sessionID: "s1", permissionID: "per_1", response: "always" } } });
    await connector.flush();
    expect(transport.events.map((e) => [e.kind, e.data.decision])).toEqual([
      ["approval.requested", "pending"],
      ["approval.decided", "approved_always"],
    ]);
  });

  it("many agents share a bounded number of clients", async () => {
    const { connector, hooks, transport } = setup();
    for (let i = 0; i < 40; i++) {
      await hooks["chat.message"]!({ sessionID: `s${i}`, agent: `agent${i}` }, {});
      await hooks["tool.execute.before"]!({ tool: "bash", sessionID: `s${i}`, callID: `c${i}` }, { args: {} });
    }
    await connector.flush();
    expect(transport.events).toHaveLength(40);
    expect(new Set(transport.events.map((e) => e.agent.id)).size).toBeLessThanOrEqual(33);
    expect((connector as any).clients.size).toBeLessThanOrEqual(33);
  });

  it("the OpenCode version comes from the first session event", async () => {
    const { connector, hooks } = setup();
    expect(connector.version).toBe("unknown");
    await hooks.event!({ event: { type: "session.created", properties: { info: { id: "s1", version: "1.19.6", agent: "plan" } } } });
    await hooks.event!({ event: { type: "session.updated", properties: { info: { id: "s1", version: "9.9.9" } } } });
    expect(connector.version).toBe("1.19.6");
  });

  it("MCP servers can be added programmatically", async () => {
    const { connector, hooks, transport } = setup();
    connector.addMcpServers(["github", "", 3 as unknown as string]);
    await hooks["tool.execute.before"]!({ tool: "github_list", sessionID: "s1", callID: "m1" }, { args: {} });
    await connector.flush();
    expect(transport.events[0]!.data).toMatchObject({ server: "github", tool: "list" });
  });
});

describe("strict mode", () => {
  it("the call proceeds when Undenia accepts the mcp.call in time", async () => {
    const { connector, hooks, transport } = setup({ strict: true });
    await expect(hooks["tool.execute.before"]!(...before())).resolves.toBeUndefined();
    await hooks["tool.execute.after"]!(...after());
    await connector.flush();
    expect(transport.events.map((e) => [e.kind, e.data.declared_before_call])).toEqual([
      ["mcp.call", true],
      ["mcp.result", undefined],
    ]);
  });

  it("the call is refused when Undenia is down, and its result is never declared", async () => {
    const transport = new MemoryTransport();
    transport.fail = new Error("connection refused");
    const { connector, hooks, errors } = setup({ strict: true, transport });
    await expect(hooks["tool.execute.before"]!(...before())).rejects.toBeInstanceOf(StrictModeError);
    transport.fail = null;
    await hooks["tool.execute.after"]!(...after());
    await connector.flush();
    expect(transport.events).toEqual([]);
    expect(connector.stats.strictRefused).toBe(1);
    expect(errors.some((e) => e.includes("strict send failed"))).toBe(true);
  });

  it("the call is refused when Undenia is too slow", async () => {
    const slow: Transport = { send: () => new Promise((r) => setTimeout(r, 1000)) };
    const { hooks, connector } = setup({ strict: true, strictTimeoutMs: 50, transport: slow });
    const t0 = performance.now();
    await expect(hooks["tool.execute.before"]!(...before())).rejects.toThrow(/strict mode/);
    expect(performance.now() - t0).toBeLessThan(800);
    expect(connector.stats).toMatchObject({ strictRefused: 1, dropped: 1 });
  });

  it("the call is refused when its event cannot be built", async () => {
    const { hooks } = setup({ strict: true });
    await expect(hooks["tool.execute.before"]!({ tool: "bash", sessionID: "s", callID: "c" }, { args: { f: () => 1 } })).rejects.toBeInstanceOf(StrictModeError);
  });

  it("a strict transport that throws synchronously refuses the call", async () => {
    const broken: Transport = {
      send: () => {
        throw new Error("sync");
      },
    };
    const { hooks } = setup({ strict: true, transport: broken });
    await expect(hooks["tool.execute.before"]!(...before())).rejects.toBeInstanceOf(StrictModeError);
  });

  it("without an injected transport, strict mode talks to the configured endpoint (Unix socket)", async () => {
    const dir = mkdtempSync(join(tmpdir(), "oc-undenia-"));
    const path = join(dir, "sdk.sock");
    const lines: string[] = [];
    const server = createServer((sock) => {
      let buf = "";
      sock.on("data", (c: Buffer) => (buf += c.toString()));
      sock.on("end", () => lines.push(...buf.split("\n").filter(Boolean)));
    });
    servers.push(server);
    await new Promise<void>((r) => server.listen(path, r));
    const connector = createConnector({ strict: true, endpoint: `unix://${path}`, flushIntervalMs: 5 });
    const hooks = connector.hooks() as unknown as AnyHooks;
    await hooks["tool.execute.before"]!(...before());
    await hooks["tool.execute.after"]!(...after());
    await connector.close();
    await new Promise((r) => setTimeout(r, 50));
    expect(lines.map((l) => JSON.parse(l).kind).sort()).toEqual(["mcp.call", "mcp.result"]);

    const down = createConnector({ strict: true, strictTimeoutMs: 200, endpoint: `unix://${join(dir, "missing.sock")}` });
    await expect((down.hooks() as unknown as AnyHooks)["tool.execute.before"]!(...before())).rejects.toBeInstanceOf(StrictModeError);
    await down.close(100);
  });
});
