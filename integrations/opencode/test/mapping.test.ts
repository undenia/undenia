// SPDX-License-Identifier: Apache-2.0
import { contentSha256 } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import {
  approvalDecidedData,
  approvalRequestedData,
  callData,
  decisionOf,
  LOCAL_SERVER,
  msToTime,
  permissionOf,
  permissionReplyOf,
  resultData,
  resultFacts,
  resultValue,
  sanitizeMcpName,
  toolPartOf,
  toolTarget,
} from "../src/core.js";

const ctx = { sessionId: "ses_1", agent: "build", parentSessionId: undefined };
const via = { name: "opencode" as const, version: "1.19.6" };

describe("toolTarget", () => {
  it("splits MCP tools on the longest configured server name", () => {
    expect(toolTarget("github_create_issue", ["github", "git"])).toEqual({ server: "github", tool: "create_issue" });
    expect(toolTarget("my_server_do", ["my", "my_server"])).toEqual({ server: "my_server", tool: "do" });
    expect(toolTarget("my_server_do", ["my_server", "my"])).toEqual({ server: "my_server", tool: "do" });
  });
  it("matches names OpenCode sanitized", () => {
    expect(sanitizeMcpName("acme.docs v2")).toBe("acme_docs_v2");
    expect(toolTarget("acme_docs_v2_search", ["acme.docs v2"])).toEqual({ server: "acme.docs v2", tool: "search" });
  });
  it("declares built-in and unknown tools as local", () => {
    expect(toolTarget("bash", ["github"])).toEqual({ server: LOCAL_SERVER, tool: "bash" });
    expect(toolTarget("github_", ["github"])).toEqual({ server: LOCAL_SERVER, tool: "github_" });
    expect(toolTarget("github", ["github"])).toEqual({ server: LOCAL_SERVER, tool: "github" });
    expect(toolTarget("x_y", [""])).toEqual({ server: LOCAL_SERVER, tool: "x_y" });
  });
});

describe("helpers", () => {
  it("msToTime", () => {
    expect(msToTime(1797947537894)).toMatch(/^2026-12-22T\d\d:\d\d:\d\d\.894000000Z$/);
    expect(msToTime(0)).toBeUndefined();
    expect(msToTime("1")).toBeUndefined();
    expect(msToTime(Number.NaN)).toBeUndefined();
    expect(msToTime(1e20)).toBeUndefined();
  });
  it("resultValue prefers the text the model sees", () => {
    expect(resultValue({ output: "x", title: "t" })).toBe("x");
    expect(resultValue({ content: [1] })).toEqual({ content: [1] });
    expect(resultValue(null)).toBe("");
    expect(resultValue(undefined)).toBe("");
  });
  it("resultFacts copies only the exit code and the truncation flag", () => {
    expect(resultFacts({ metadata: { exit: 2, truncated: true, output: "secret", filepath: "/x" } })).toEqual({ exit_code: 2, output_truncated: true });
    expect(resultFacts({ metadata: { exit: 1.5, truncated: "no" } })).toEqual({});
    expect(resultFacts({ metadata: null })).toEqual({});
    expect(resultFacts(null)).toEqual({});
    expect(resultFacts("x")).toEqual({});
  });
  it("decisionOf", () => {
    expect(decisionOf("once")).toBe("approved");
    expect(decisionOf("allow")).toBe("approved");
    expect(decisionOf("always")).toBe("approved_always");
    expect(decisionOf("reject")).toBe("rejected");
    expect(decisionOf("deny")).toBe("rejected");
    expect(decisionOf(undefined)).toBe("unknown");
  });
});

describe("event data", () => {
  it("callData carries identity, via and hashes only", () => {
    const d = callData({ toolName: "bash", callId: "c1", argsSha256: contentSha256({ a: 1 }), mcpServers: [], ctx: { ...ctx, parentSessionId: "ses_0" }, via });
    expect(d).toEqual({
      session_id: "ses_1",
      opencode_agent: "build",
      parent_session_id: "ses_0",
      via,
      server: LOCAL_SERVER,
      tool: "bash",
      call_id: "c1",
      args_sha256: contentSha256({ a: 1 }),
    });
    const anonymous = callData({ toolName: "bash", callId: "c1", argsSha256: "h", mcpServers: [], ctx: { sessionId: "s", agent: undefined, parentSessionId: undefined }, via });
    expect(anonymous).not.toHaveProperty("opencode_agent");
  });
  it("resultData facts cannot override the mapped members", () => {
    const d = resultData({
      toolName: "bash",
      callId: "c1",
      argsSha256: "a",
      result: "out",
      facts: { call_id: "evil", exit_code: 0 },
      error: true,
      startedAt: "s",
      endedAt: "e",
      mcpServers: [],
      ctx,
      via,
    });
    expect(d).toMatchObject({ call_id: "c1", exit_code: 0, error: "tool_error", started_at: "s", ended_at: "e", result_sha256: contentSha256("out") });
  });
});

describe("toolPartOf", () => {
  const part = (state: unknown, extra: Record<string, unknown> = {}) => ({
    type: "message.part.updated",
    properties: { part: { type: "tool", tool: "read", callID: "c1", sessionID: "s1", state, ...extra } },
  });
  it("reads finished tool parts", () => {
    expect(toolPartOf(part({ status: "completed", input: { a: 1 }, output: "o", metadata: { exit: 0 }, time: { start: 1797947537894, end: 1797947537900 } }))).toMatchObject({
      status: "completed",
      result: "o",
      facts: { exit_code: 0 },
      input: { a: 1 },
    });
    expect(toolPartOf(part({ status: "error", error: "boom" }))).toMatchObject({ status: "error", result: "boom", input: {}, startedAt: undefined });
    expect(toolPartOf(part({ status: "completed" }))).toMatchObject({ result: "" });
    expect(toolPartOf(part({ status: "error" }))).toMatchObject({ result: "" });
  });
  it("ignores everything else", () => {
    expect(toolPartOf(part({ status: "running" }))).toBeUndefined();
    expect(toolPartOf(part(null))).toBeUndefined();
    expect(toolPartOf(part({ status: "completed" }, { type: "text" }))).toBeUndefined();
    expect(toolPartOf(part({ status: "completed" }, { callID: "" }))).toBeUndefined();
    expect(toolPartOf({ type: "message.part.updated", properties: { part: null } })).toBeUndefined();
    expect(toolPartOf({ type: "message.part.updated", properties: null })).toBeUndefined();
    expect(toolPartOf({ type: "session.idle", properties: {} })).toBeUndefined();
    expect(toolPartOf(null)).toBeUndefined();
    expect(toolPartOf("x")).toBeUndefined();
  });
});

describe("permissions", () => {
  it("reads the 1.19 event shape", () => {
    const p = permissionOf({ id: "per_1", sessionID: "s", permission: "bash", patterns: ["rm -rf x"], metadata: { command: "rm -rf x" }, tool: { callID: "c9" } });
    expect(p).toMatchObject({ id: "per_1", permission: "bash", callId: "c9" });
    const data = approvalRequestedData(p!, ctx, via);
    expect(data).toMatchObject({ request_id: "per_1", action: "opencode.permission.bash", decision: "pending", approver: "", call_id: "c9" });
    expect(JSON.stringify(data)).not.toContain("rm -rf");
  });
  it("reads the older hook shape (type, pattern, title, callID)", () => {
    const p = permissionOf({ id: "per_2", sessionID: "s", type: "edit", pattern: "src/*", title: "Edit file", callID: "c2" });
    expect(p).toMatchObject({ permission: "edit", callId: "c2" });
    expect(approvalRequestedData({ ...p!, callId: undefined }, ctx, via)).not.toHaveProperty("call_id");
  });
  it("rejects incomplete prompts", () => {
    expect(permissionOf({ id: "x", sessionID: "s" })).toBeUndefined();
    expect(permissionOf(null)).toBeUndefined();
    expect(permissionOf({ id: "x", sessionID: "s", permission: "bash", tool: "str" })).toMatchObject({ callId: undefined });
  });
  it("reads replies, old and new", () => {
    expect(permissionReplyOf({ type: "permission.replied", properties: { sessionID: "s", requestID: "per_1", reply: "once" } })).toEqual({ id: "per_1", sessionId: "s", decision: "approved" });
    expect(permissionReplyOf({ type: "permission.replied", properties: { sessionID: "s", permissionID: "per_1", response: "reject" } })).toEqual({
      id: "per_1",
      sessionId: "s",
      decision: "rejected",
    });
    expect(permissionReplyOf({ type: "permission.replied", properties: { sessionID: "s" } })).toBeUndefined();
    expect(permissionReplyOf({ type: "permission.replied", properties: null })).toBeUndefined();
    expect(permissionReplyOf({ type: "other", properties: {} })).toBeUndefined();
    expect(permissionReplyOf(undefined)).toBeUndefined();
  });
  it("approvalDecidedData", () => {
    expect(approvalDecidedData({ id: "p", permission: undefined, decision: "rejected", approver: "me", callId: undefined, ctx, via })).toMatchObject({
      action: "opencode.permission.unknown",
      approver: "me",
    });
  });
});
