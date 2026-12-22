// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it, vi } from "vitest";

import entry from "../src/index.js";
import { BLOCK_REASON, registerConnector, TOOL_HOOK_PRIORITY } from "../src/plugin.js";
import { CaptureTransport, connect, FakeApi, fixture, replay, unreachable } from "./helpers.js";

const toolEvent = { toolName: "exec", params: { command: "rm -rf /tmp/x" }, runId: "run-1", toolCallId: "call-9" };
const toolCtx = { agentId: "ops", sessionId: "sess-1", runId: "run-1", toolName: "exec", toolCallId: "call-9" };

describe("plugin entry", () => {
  it("declares the plugin and registers the hooks", () => {
    const e = entry as { id: string; name: string; configSchema: unknown; register(api: FakeApi): void };
    expect(e.id).toBe("undenia");
    expect(e.name).toBe("Undenia");
    const api = new FakeApi({ endpoint: "unix:///nonexistent/undenia.sock" });
    e.register(api);
    expect(api.registrations.map((r) => r.hook).sort()).toEqual(["after_tool_call", "before_tool_call", "gateway_stop", "llm_input", "llm_output", "model_call_ended"]);
    return Promise.all(api.disposers.map((d) => d()));
  });
});

describe("registration", () => {
  it("registers the tool gate with a very low priority, so other gates run first", () => {
    const { api, handle } = connect();
    expect(api.hooks("before_tool_call")[0]!.options).toEqual({ priority: TOOL_HOOK_PRIORITY });
    expect(api.infos.join()).toContain("recording model calls and tool calls");
    return handle.close();
  });

  it("strict mode asks OpenClaw for a little more than its own timeout", () => {
    const { api, handle } = connect({ strict: true, strictTimeoutMs: 700 });
    expect(api.hooks("before_tool_call")[0]!.options).toEqual({ priority: TOOL_HOOK_PRIORITY, timeoutMs: 1700 });
    expect(api.infos.join()).toContain("strict mode, 700 ms");
    return handle.close();
  });

  it("recordModelCalls / recordToolCalls turn hook groups off", async () => {
    const a = connect({ recordModelCalls: false });
    expect(a.api.hooks("llm_input")).toHaveLength(0);
    expect(a.api.hooks("before_tool_call")).toHaveLength(1);
    const b = connect({ recordToolCalls: false, recordModelCalls: false });
    expect(b.api.hooks("before_tool_call")).toHaveLength(0);
    expect(b.api.infos.join()).toContain("recording nothing");
    await a.handle.close();
    await b.handle.close();
  });

  it("registers in every registration pass (OpenClaw may route events to any of them)", async () => {
    const api = new FakeApi({}, {}, undefined, "discovery");
    const transport = new CaptureTransport();
    const before = process.listenerCount("beforeExit");
    const handle = registerConnector(api, { transport, flushIntervalMs: 5 });
    expect(api.hooks("before_tool_call")).toHaveLength(1);
    expect(process.listenerCount("beforeExit")).toBe(before); // nothing started yet
    await api.fire("before_tool_call", toolEvent, toolCtx);
    expect(process.listenerCount("beforeExit")).toBe(before + 1);
    await api.fire("after_tool_call", toolEvent, toolCtx);
    expect(process.listenerCount("beforeExit")).toBe(before + 1);
    expect(await handle.close()).toBe(true);
    expect(process.listenerCount("beforeExit")).toBe(before);
    expect(transport.events).toHaveLength(2);
  });

  it("an invalid configuration records nothing and says why", async () => {
    const api = new FakeApi({ strict: "please" });
    const handle = registerConnector(api, { transport: new CaptureTransport(), flushOnExit: false });
    expect(api.registrations).toHaveLength(0);
    expect(api.warnings.join()).toContain("strict: expected true or false");
    expect(await handle.close()).toBe(true);
  });

  it("an unusable endpoint records nothing, but strict mode then blocks every tool call", async () => {
    // Credentials in the URL: the SDK refuses the endpoint.
    const endpoint = "https://user:pw@gw.example.com";
    const api = new FakeApi({ endpoint });
    const handle = registerConnector(api, { flushOnExit: false });
    expect(api.registrations).toHaveLength(0);
    expect(api.warnings.join()).toContain("cannot reach Undenia");
    await handle.close();

    expect(api.warnings.join()).not.toContain("pw");
    const strict = new FakeApi({ endpoint, strict: true });
    registerConnector(strict, { flushOnExit: false });
    expect(await strict.fire("before_tool_call", toolEvent, toolCtx)).toEqual({ block: true, blockReason: BLOCK_REASON });
  });

  it("works without a runtime version, MCP config or logger", async () => {
    const api = new FakeApi({}, null, {});
    (api as { logger: unknown }).logger = undefined;
    const transport = new CaptureTransport();
    const handle = registerConnector(api, { transport, flushIntervalMs: 5, flushOnExit: false });
    await api.fire("before_tool_call", toolEvent, toolCtx);
    await handle.close();
    expect(transport.events[0].data.via).toEqual({ name: "openclaw" });
  });

  it("tools of configured MCP servers keep their server name", async () => {
    const { api, transport, handle } = connect({}, { config: { mcp: { servers: { github: { url: "https://x" } } } } });
    await api.fire("before_tool_call", { ...toolEvent, toolName: "github__create_issue" }, toolCtx);
    await handle.close();
    expect(transport.events[0].data).toMatchObject({ server: "github", tool: "create_issue" });
  });
});

describe("default mode", () => {
  it("declares the tool call without delaying it, and its result", async () => {
    const { api, transport, handle } = connect({ agentId: "fixed-agent" });
    const decision = api.hooks("before_tool_call")[0]!.handler(toolEvent, toolCtx);
    expect(decision).toBeUndefined(); // synchronous: no promise, no delay
    await api.fire("after_tool_call", { ...toolEvent, result: { ok: true }, durationMs: 5 }, toolCtx);
    await handle.close();
    expect(transport.events.map((e) => [e.kind, e.agent.id, e.data.call_id])).toEqual([
      ["mcp.call", "fixed-agent", "call-9"],
      ["mcp.result", "fixed-agent", "call-9"],
    ]);
  });

  it("generates a call id when OpenClaw gives none", async () => {
    const { api, transport, handle } = connect();
    await api.fire("before_tool_call", { toolName: "exec", params: {} }, {});
    await handle.close();
    expect(transport.events[0].data.call_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(transport.events[0].agent.id).toBe("openclaw");
  });

  it("pairs model attempts per run, and still answers without a run id", async () => {
    const { api, transport, handle } = connect();
    const ctx = { agentId: "main", sessionId: "s" };
    await api.fire("llm_output", { runId: "r0" }, ctx); // response without a seen request
    await api.fire("llm_input", { runId: "r1" }, ctx);
    await api.fire("llm_output", { runId: "r1" }, ctx);
    await api.fire("llm_input", { runId: "r1" }, ctx);
    await api.fire("llm_output", { runId: "r1" }, ctx);
    await api.fire("llm_input", {}, ctx);
    await api.fire("llm_output", {}, ctx);
    await handle.close();
    const ids = transport.events.map((e) => e.data.request_id);
    expect(ids.slice(0, 5)).toEqual(["r0:1", "r1:1", "r1:1", "r1:2", "r1:2"]);
    expect(ids[5]).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("counts provider requests per model attempt, and survives odd payloads", async () => {
    const errors: string[] = [];
    const { api, transport, handle } = connect({}, { onError: (m) => errors.push(m) });
    await api.fire("llm_input", { runId: "r" }, {});
    await api.fire("model_call_ended", { runId: "r" }, {});
    await api.fire("model_call_ended", {}, { runId: "r" });
    await api.fire("model_call_ended", {}, {});
    api.hooks("model_call_ended")[0]!.handler(null, null);
    await api.fire("llm_output", { runId: "r" }, {});
    await api.fire("llm_input", { runId: "r" }, {});
    await api.fire("llm_output", { runId: "r" }, {});
    await handle.close();
    const responses = transport.events.filter((e) => e.kind === "llm.response");
    expect(responses[0].data.provider_calls).toBe(2);
    expect(responses[1].data).not.toHaveProperty("provider_calls");
    expect(errors.join()).toContain("model_call_ended not counted");
  });

  it("forgets old runs (bounded memory)", async () => {
    const { api, transport, handle } = connect({ queueSize: 10_000 }, { flushIntervalMs: 50 });
    for (let i = 0; i < 4100; i++) api.hooks("llm_input")[0]!.handler({ runId: `r${i}` }, {});
    await api.fire("llm_input", { runId: "r0" }, {});
    await handle.close(10_000);
    expect(transport.events.at(-1).data.request_id).toBe("r0:1");
  });

  it("gateway_stop and dispose flush and close", async () => {
    const { api, transport } = connect();
    await api.fire("before_tool_call", toolEvent, toolCtx);
    await api.fire("gateway_stop", {}, {});
    expect(transport.events).toHaveLength(1);
    await Promise.all(api.disposers.map((d) => d()));
    await api.fire("before_tool_call", toolEvent, toolCtx);
    expect(transport.events).toHaveLength(1);
  });

  it("a beforeExit flush sends what is still queued", async () => {
    const transport = new CaptureTransport();
    const api = new FakeApi();
    const before = process.listenerCount("beforeExit");
    const handle = registerConnector(api, { transport, flushIntervalMs: 60_000 });
    await api.fire("before_tool_call", toolEvent, toolCtx);
    expect(process.listenerCount("beforeExit")).toBe(before + 1);
    process.emit("beforeExit", 0);
    process.emit("beforeExit", 0); // already flushing: no second flush
    await vi.waitFor(() => {
      expect(transport.events).toHaveLength(1);
    });
    process.emit("beforeExit", 0); // nothing pending
    await handle.close();
    expect(process.listenerCount("beforeExit")).toBe(before);
  });

  it("replays a whole captured run with an older host too", async () => {
    const { api, transport, handle } = connect({}, { runtime: { version: "2026.11.1" } });
    await replay(api, fixture("2026.11.1", "ok"));
    await handle.close();
    expect(transport.events).toHaveLength(4);
    expect(transport.events[0].data.via.version).toBe("2026.11.1");
  });
});

describe("strict mode", () => {
  it("lets the call run once the declaration is accepted", async () => {
    const { api, transport, handle } = connect({ strict: true });
    const decision = api.hooks("before_tool_call")[0]!.handler(toolEvent, toolCtx);
    expect(decision).toBeInstanceOf(Promise);
    expect(await decision).toBeUndefined();
    expect(transport.events.map((e) => e.kind)).toEqual(["mcp.call"]);
    expect(handle.recorder!.stats.strictAccepted).toBe(1);
    await handle.close();
  });

  it("blocks the call when Undenia refuses it, and queues a blocked result", async () => {
    const transport = new CaptureTransport();
    transport.failWith = unreachable();
    const errors: string[] = [];
    const { api, handle } = connect({ strict: true }, { transport, onError: (m) => errors.push(m) });
    expect(await api.fire("before_tool_call", toolEvent, toolCtx)).toEqual({ block: true, blockReason: BLOCK_REASON });
    expect(errors.join()).toContain("strict mcp.call not accepted: unix socket: ECONNREFUSED");
    transport.failWith = null; // Undenia is back: the queued blocked result goes out
    await handle.close();
    const [blocked] = transport.events;
    expect(blocked.kind).toBe("mcp.result");
    expect(blocked.data).toMatchObject({ error: "blocked_by_undenia_strict_mode", call_id: "call-9", connector_dropped: 1 });
    expect(handle.recorder!.stats).toMatchObject({ strictFailed: 1, strictAccepted: 0 });
  });

  it("blocks the call when Undenia does not answer in time", async () => {
    const transport = new CaptureTransport();
    transport.hang = true;
    const { api, handle } = connect({ strict: true, strictTimeoutMs: 100 }, { transport });
    const t0 = performance.now();
    expect(await api.fire("before_tool_call", toolEvent, toolCtx)).toEqual({ block: true, blockReason: BLOCK_REASON });
    const elapsed = performance.now() - t0;
    expect(elapsed).toBeGreaterThanOrEqual(95);
    expect(elapsed).toBeLessThan(1000);
    void handle.close(50);
  });

  it("blocks the call when the event cannot be built", async () => {
    const { api, handle } = connect({ strict: true });
    const poisoned = Object.defineProperty({}, "toolName", { get: () => { throw new Error("boom"); } });
    expect(await api.fire("before_tool_call", poisoned, toolCtx)).toEqual({ block: true, blockReason: BLOCK_REASON });
    await handle.close();
  });

  it("blocks the call after the connector was closed", async () => {
    const { api, handle } = connect({ strict: true });
    await handle.close();
    expect(await api.fire("before_tool_call", toolEvent, toolCtx)).toEqual({ block: true, blockReason: BLOCK_REASON });
  });
});
