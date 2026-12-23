// SPDX-License-Identifier: Apache-2.0
import { contentSha256 } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import {
  buildEvents,
  hashValue,
  isRouted,
  LOCAL_SERVER,
  type MapOptions,
  outcomeFacts,
  type PendingCalls,
  pendingKey,
  phaseOf,
  toolFacts,
  versionOf,
} from "../src/mapping.js";
import { legacy, sdkPost, sdkPre } from "./helpers.js";

const opts = (over: Partial<MapOptions> = {}): MapOptions => ({ mode: "post", unique: "u1", ...over });

class MemPending implements PendingCalls {
  readonly entries: [string, string][] = [];
  put(key: string, id: string): void {
    this.entries.push([key, id]);
  }
  take(key: string): string | undefined {
    const at = this.entries.findIndex((e) => e[0] === key);
    return at < 0 ? undefined : this.entries.splice(at, 1)[0]![1];
  }
}

describe("phaseOf / toolFacts", () => {
  it("recognises both payload shapes", () => {
    expect(phaseOf({ hookName: "tool_call" })).toBe("pre");
    expect(phaseOf({ hookName: "PreToolUse" })).toBe("pre");
    expect(phaseOf({ hookName: "tool_result" })).toBe("post");
    expect(phaseOf({ hookName: "PostToolUse" })).toBe("post");
    expect(phaseOf({ hookName: "agent_start" })).toBeUndefined();
    expect(phaseOf({ hookName: 3 })).toBeUndefined();
  });

  it("ignores payloads that are not tool hooks", () => {
    expect(toolFacts(null)).toBeUndefined();
    expect(toolFacts([])).toBeUndefined();
    expect(toolFacts({ hookName: "TaskStart" })).toBeUndefined();
    expect(toolFacts({ hookName: "PreToolUse", preToolUse: {} })).toBeUndefined();
  });

  it("reads an SDK post payload", () => {
    const f = toolFacts(sdkPost())!;
    expect(f).toMatchObject({
      phase: "post",
      format: "sdk",
      toolName: "run_commands",
      callId: "call_0",
      argsForm: "input",
      resultForm: "output",
      durationMs: 7,
      taskId: "conv_1",
      clineAgentId: "agent_1",
      rootSessionId: "root_1",
      iteration: 1,
      success: true,
    });
    expect(f.parentAgentId).toBeUndefined();
  });

  it("reads a legacy post payload", () => {
    const f = toolFacts(legacy("PostToolUse"))!;
    expect(f).toMatchObject({ format: "legacy", callId: undefined, argsForm: "parameters", resultForm: "text", durationMs: 484, clineVersion: "3.82.0", modelProvider: "openai", model: "fake-model" });
  });

  it("accepts executionTimeMs as a string (protobuf int64 in JSON)", () => {
    const p = legacy("PostToolUse");
    p.postToolUse.executionTimeMs = "12";
    expect(toolFacts(p)!.durationMs).toBe(12);
  });

  it("splits SDK MCP tool names and reads legacy use_mcp_tool", () => {
    const sdk = toolFacts(sdkPre({ tool_call: { id: "c", name: "records__lookup", input: {} } }))!;
    expect([sdk.mcpServer, sdk.mcpTool]).toEqual(["records", "lookup"]);
    const odd = toolFacts(sdkPre({ tool_call: { id: "c", name: "__x", input: {} } }))!;
    expect(odd.mcpServer).toBeUndefined();
    const leg = toolFacts(legacy("PreToolUse", { preToolUse: { toolName: "use_mcp_tool", parameters: { server_name: "records", tool_name: "lookup", arguments: "{}" } } }))!;
    expect([leg.mcpServer, leg.mcpTool]).toEqual(["records", "lookup"]);
  });

  it("marks a missing result", () => {
    const p = sdkPost();
    delete p.tool_result.output;
    expect(toolFacts(p)!.resultMissing).toBe(true);
    const l = legacy("PostToolUse");
    delete l.postToolUse.result;
    expect(toolFacts(l)!.resultMissing).toBe(true);
  });
});

describe("hashValue", () => {
  it("is the SDK's content hash", () => {
    expect(hashValue({ a: 1 })).toEqual({ sha256: contentSha256({ a: 1 }), fallback: false });
    expect(hashValue(undefined).sha256).toBe(contentSha256(""));
  });

  it("falls back to sorted JSON for values the SDK refuses", () => {
    let deep: unknown = "x";
    for (let i = 0; i < 40; i++) deep = { d: deep };
    const h = hashValue(deep);
    expect(h.fallback).toBe(true);
    expect(h.sha256).toMatch(/^[A-Za-z0-9_-]{43}$/);
    const cyclic: Record<string, unknown> = { b: 1n };
    cyclic.self = cyclic;
    expect(hashValue(cyclic).fallback).toBe(true);
    expect(hashValue(() => 1).fallback).toBe(true);
  });
});

describe("outcomeFacts", () => {
  it("reads exit codes and failed items of SDK results", () => {
    const fail = toolFacts(sdkPost({ tool_result: { id: "c", name: "run_commands", input: {}, output: [{ error: "Command exited with code 3", success: false }] } }))!;
    expect(outcomeFacts(fail)).toEqual({ failed_items: 1, items: 1, exit_code: 3 });
    expect(outcomeFacts(toolFacts(sdkPost())!)).toEqual({ exit_code: 0 });
    const read = toolFacts(sdkPost({ tool_result: { id: "c", name: "read_files", input: {}, output: [{ success: true }, { success: false }] } }))!;
    expect(outcomeFacts(read)).toEqual({ failed_items: 1, items: 2 });
    const editor = toolFacts(sdkPost({ tool_result: { id: "c", name: "editor", input: {}, output: { success: true } } }))!;
    expect(outcomeFacts(editor)).toEqual({});
    const odd = toolFacts(sdkPost({ tool_result: { id: "c", name: "run_commands", input: {}, output: [{ error: "killed" }] } }))!;
    expect(outcomeFacts(odd)).toEqual({});
    expect(outcomeFacts(toolFacts(sdkPre())!)).toEqual({});
  });

  it("reads the exit code of legacy execute_command results", () => {
    expect(outcomeFacts(toolFacts(legacy("PostToolUse"))!)).toEqual({ exit_code: 0 });
    const l = legacy("PostToolUse");
    l.postToolUse.result = "Command failed with exit code 3.";
    expect(outcomeFacts(toolFacts(l)!)).toEqual({ exit_code: 3 });
    l.postToolUse.result = "Output only";
    expect(outcomeFacts(toolFacts(l)!)).toEqual({});
  });
});

describe("buildEvents", () => {
  it("post mode: nothing before, call and result after", () => {
    expect(buildEvents(sdkPre(), opts())).toEqual([]);
    const events = buildEvents(sdkPost(), opts({ clineVersion: "3.0.77" }));
    expect(events.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result"]);
    const [call, result] = events.map((e) => e.data);
    expect(call).toMatchObject({
      server: LOCAL_SERVER,
      tool: "run_commands",
      call_id: "call_0",
      args_sha256: contentSha256({ commands: ["echo hi"] }),
      args_form: "input",
      via: { name: "cline", version: "3.0.77" },
      task_id: "conv_1",
      cline_agent_id: "agent_1",
      root_session_id: "root_1",
      iteration: 1,
      workspace_sha256: contentSha256("/home/user/project"),
      cline_hook: "tool_result",
    });
    expect(result).toMatchObject({ status: "ok", exit_code: 0, duration_ms: 7, result_form: "output" });
    expect(result!.result_sha256).toBe(contentSha256([{ query: "echo hi", result: "hi\n", success: true }]));
    expect(JSON.stringify(events)).not.toContain("alice");
  });

  it("pre-and-post mode: the call first, then the result alone", () => {
    const pre = buildEvents(sdkPre(), opts({ mode: "pre-and-post" }));
    expect(pre).toHaveLength(1);
    expect(pre[0]!.data).toMatchObject({ declared_before_call: true, call_id: "call_0", parent_agent_id: "agent_0" });
    const post = buildEvents(sdkPost(), opts({ mode: "pre-and-post" }));
    expect(post.map((e) => e.kind)).toEqual(["mcp.result"]);
    expect(post[0]!.data.call_id).toBe("call_0");
  });

  it("derives call ids for legacy payloads and pairs pre with post", () => {
    const pending = new MemPending();
    const pre = buildEvents(legacy("PreToolUse"), opts({ mode: "pre-and-post", pending }));
    expect(pre[0]!.data.call_id_derived).toBe(true);
    expect(pending.entries).toHaveLength(1);
    const post = buildEvents(legacy("PostToolUse"), opts({ mode: "pre-and-post", pending, unique: "u2" }));
    expect(post[0]!.data.call_id).toBe(pre[0]!.data.call_id);
    expect(pending.entries).toHaveLength(0);
    // Without its pre (hook added mid-task), the result gets its own id.
    const alone = buildEvents(legacy("PostToolUse"), opts({ mode: "pre-and-post", pending, unique: "u3" }));
    expect(alone[0]!.data.call_id).not.toBe(pre[0]!.data.call_id);
  });

  it("post mode with legacy payloads: distinct ids for identical calls", () => {
    const a = buildEvents(legacy("PostToolUse"), opts({ unique: "a" }));
    const b = buildEvents(legacy("PostToolUse"), opts({ unique: "b" }));
    expect(a[0]!.data.call_id).not.toBe(b[0]!.data.call_id);
    expect(a[0]!.data.call_id).toBe(a[1]!.data.call_id);
    expect(a[0]!.data).toMatchObject({ args_form: "parameters", model_provider: "openai", model: "fake-model", via: { name: "cline", version: "3.82.0" } });
    expect(a[1]!.data).toMatchObject({ result_form: "text", exit_code: 0, status: "ok", result_sha256: contentSha256("Command executed successfully (exit code 0).\nOutput:\nhi") });
  });

  it("maps every kind of failure", () => {
    const toolError = buildEvents(
      sdkPost({ tool_result: { id: "c", name: "editor", input: {}, output: "boom", error: "boom at /secret/path" } }),
      opts(),
    )[1]!.data;
    expect(toolError).toMatchObject({ status: "error", error: "tool_error", error_sha256: contentSha256("boom at /secret/path") });
    const legacyError = legacy("PostToolUse");
    legacyError.postToolUse.success = false;
    expect(buildEvents(legacyError, opts())[1]!.data).toMatchObject({ status: "error", error: "tool_error" });
    const item = buildEvents(sdkPost({ tool_result: { id: "c", name: "read_files", input: {}, output: [{ success: false }] } }), opts())[1]!.data;
    expect(item).toMatchObject({ status: "error", error: "item_failed", failed_items: 1 });
    const cmd = legacy("PostToolUse");
    cmd.postToolUse.result = "Command failed with exit code 2.";
    expect(buildEvents(cmd, opts())[1]!.data).toMatchObject({ status: "error", error: "command_failed", exit_code: 2 });
  });

  it("skips MCP servers routed through the gateway", () => {
    const routed = sdkPost({ tool_result: { id: "c", name: "records__lookup", input: { q: 1 }, output: "r" } });
    expect(buildEvents(routed, opts({ skipServers: ["records"] }))).toEqual([]);
    const other = buildEvents(routed, opts({ skipServers: ["web"] }));
    expect(other[0]!.data).toMatchObject({ server: LOCAL_SERVER, tool: "records__lookup", mcp_server: "records", mcp_tool: "lookup" });
    expect(isRouted(toolFacts(routed)!, undefined)).toBe(false);
  });

  it("flags values hashed by the fallback and missing results", () => {
    let deep: unknown = 1;
    for (let i = 0; i < 40; i++) deep = [deep];
    const p = sdkPost({ tool_result: { id: "c", name: "x", input: deep } });
    const [call, result] = buildEvents(p, opts()).map((e) => e.data);
    expect(call!.args_hash).toBe("json-sorted");
    expect(result!.result_missing).toBe(true);
    const q = sdkPost({ tool_result: { id: "c", name: "x", input: {}, output: deep } });
    expect(buildEvents(q, opts())[1]!.data.result_hash).toBe("json-sorted");
  });

  it("never copies the user id or the workspace path", () => {
    const text = JSON.stringify([...buildEvents(sdkPost(), opts()), ...buildEvents(legacy("PostToolUse"), opts())]);
    expect(text).not.toContain("alice");
    expect(text).not.toContain("machine-id-hash");
    expect(text).not.toContain("/home/user");
  });

  it("leaves out unknown models", () => {
    const p = legacy("PostToolUse", { model: { provider: "unknown", slug: "unknown" } });
    const data = buildEvents(p, opts())[0]!.data;
    expect(data.model).toBeUndefined();
    expect(data.model_provider).toBeUndefined();
  });
});

describe("versionOf / pendingKey", () => {
  it("prefers the payload's version", () => {
    expect(versionOf(toolFacts(legacy("PostToolUse"))!, "1.0.0")).toBe("3.82.0");
    expect(versionOf(toolFacts(sdkPost())!, "3.0.77")).toBe("3.0.77");
    expect(versionOf(toolFacts(sdkPost())!, undefined)).toBe("unknown");
  });

  it("keys on task, tool and arguments", () => {
    const f = toolFacts(legacy("PreToolUse"))!;
    expect(pendingKey(f, "a")).not.toBe(pendingKey(f, "b"));
    expect(pendingKey(f, "a")).toBe(pendingKey(f, "a"));
    expect(pendingKey({ ...f, taskId: undefined }, "a")).not.toBe(pendingKey(f, "a"));
  });
});
