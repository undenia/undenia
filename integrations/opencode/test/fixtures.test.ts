// SPDX-License-Identifier: Apache-2.0
// Replays hook calls recorded from a real OpenCode (test/support/capture.mjs)
// and checks the declared events.
import { canonicalize, contentSha256, sha256B64url } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import { type Declared, type FixtureLine, loadFixtures, replay } from "./helpers.js";

const fixtures = loadFixtures();

function hookCall(lines: FixtureLine[], hook: string, n = 0): FixtureLine {
  const found = lines.filter((l) => l.hook === hook)[n];
  if (!found) throw new Error(`no ${hook} #${n}`);
  return found;
}

function kinds(events: Declared[]): string[] {
  return events.map((e) => e.kind);
}

function checkCommon(e: Declared): void {
  expect(e.type).toBe("declared");
  expect(e.data.via).toEqual({ name: "opencode", version: fixtures.opencode });
  expect(e.data).not.toHaveProperty("source");
  expect(typeof e.data.session_id).toBe("string");
}

describe("fixtures from OpenCode " + fixtures.opencode, () => {
  it("bash: one mcp.call before, one mcp.result after, hashes of args and output", async () => {
    const lines = fixtures.scenarios.bash!;
    const { transport } = await replay(lines);
    const events = transport.events;
    expect(kinds(events)).toEqual(["mcp.call", "mcp.result"]);
    events.forEach(checkCommon);
    const before = hookCall(lines, "tool.execute.before");
    const after = hookCall(lines, "tool.execute.after");
    const [call, result] = events as [Declared, Declared];
    expect(call.agent.id).toBe("opencode/build");
    expect(call.data).toMatchObject({
      server: "opencode:local",
      tool: "bash",
      call_id: before.input.callID,
      session_id: before.input.sessionID,
      opencode_agent: "build",
      args_sha256: contentSha256(before.output.args),
    });
    expect(result.data).toMatchObject({
      server: "opencode:local",
      tool: "bash",
      call_id: before.input.callID,
      args_sha256: call.data.args_sha256,
      result_sha256: sha256B64url(new TextEncoder().encode(after.output.output)),
      exit_code: 0,
      output_truncated: false,
    });
    expect(result.data).not.toHaveProperty("error");
  });

  it("bash-fail: a non-zero exit is a result with its exit code, not a tool error", async () => {
    const { transport } = await replay(fixtures.scenarios["bash-fail"]!);
    const result = transport.events.find((e) => e.kind === "mcp.result")!;
    expect(result.data.exit_code).toBe(3);
    expect(result.data).not.toHaveProperty("error");
  });

  it("read-missing: a failing tool has no tool.execute.after; the result comes from the part event", async () => {
    const lines = fixtures.scenarios["read-missing"]!;
    expect(lines.some((l) => l.hook === "tool.execute.after")).toBe(false);
    const { transport, connector } = await replay(lines);
    expect(kinds(transport.events)).toEqual(["mcp.call", "mcp.result"]);
    const [call, result] = transport.events as [Declared, Declared];
    expect(result.data).toMatchObject({ tool: "read", call_id: call.data.call_id, args_sha256: call.data.args_sha256, error: "tool_error" });
    const errorPart = lines.find((l) => l.hook === "event" && l.input.event.properties?.part?.state?.status === "error")!;
    expect(result.data.result_sha256).toBe(contentSha256(errorPart.input.event.properties.part.state.error));
    expect(result.data.started_at).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{9}Z$/);
    expect(result.data.ended_at).toMatch(/Z$/);
    expect(result.data).not.toHaveProperty("declared_from");
    expect(connector.stats.fromEvents).toBe(1);
  });

  it("write: file content is hashed, never copied", async () => {
    const lines = fixtures.scenarios.write!;
    const { transport } = await replay(lines);
    expect(kinds(transport.events)).toEqual(["mcp.call", "mcp.result"]);
    const before = hookCall(lines, "tool.execute.before");
    expect(transport.events[0]!.data.args_sha256).toBe(contentSha256(before.output.args));
    expect(transport.raw.join("\n")).not.toContain("WRITTEN-MARK");
  });

  it("mcp: MCP tools go through the same hooks; server and tool are split", async () => {
    const lines = fixtures.scenarios.mcp!;
    const { transport } = await replay(lines);
    const [call, result] = transport.events as [Declared, Declared];
    expect(call.data).toMatchObject({ server: "fakemcp", tool: "lookup" });
    const after = hookCall(lines, "tool.execute.after");
    expect(typeof after.output.output).not.toBe("string");
    expect(result.data.result_sha256).toBe(sha256B64url(canonicalize(after.output)));
  });

  it("mcp without the config hook: the tool is declared as a local tool", async () => {
    const lines = fixtures.scenarios.mcp!.filter((l) => l.hook !== "config");
    const { transport } = await replay(lines);
    expect(transport.events[0]!.data).toMatchObject({ server: "opencode:local", tool: "fakemcp_lookup" });
  });

  it("subagent: tool calls of a task subagent are seen, attributed to the subagent with its parent session", async () => {
    const lines = fixtures.scenarios.subagent!;
    const { transport } = await replay(lines);
    const events = transport.events;
    expect(kinds(events)).toEqual(["mcp.call", "mcp.call", "mcp.result", "mcp.result"]);
    const task = events.filter((e) => e.data.tool === "task");
    const bash = events.filter((e) => e.data.tool === "bash");
    expect(task).toHaveLength(2);
    expect(bash).toHaveLength(2);
    expect(task.every((e) => e.agent.id === "opencode/build" && !("parent_session_id" in e.data))).toBe(true);
    expect(bash.every((e) => e.agent.id === "opencode/general" && e.data.opencode_agent === "general")).toBe(true);
    expect(bash[0]!.data.parent_session_id).toBe(task[0]!.data.session_id);
    expect(bash[0]!.data.session_id).not.toBe(task[0]!.data.session_id);
  });

  it("permission-rejected: approval requested and decided, then the tool error", async () => {
    const lines = fixtures.scenarios["permission-rejected"]!;
    const { transport } = await replay(lines);
    const events = transport.events;
    expect(kinds(events)).toEqual(["mcp.call", "approval.requested", "approval.decided", "mcp.result"]);
    const [call, requested, decided, result] = events as [Declared, Declared, Declared, Declared];
    expect(requested.data).toMatchObject({ action: "opencode.permission.bash", approver: "", decision: "pending", call_id: call.data.call_id });
    expect(typeof requested.data.details_sha256).toBe("string");
    expect(decided.data).toMatchObject({
      request_id: requested.data.request_id,
      action: "opencode.permission.bash",
      approver: "local-user",
      decision: "rejected",
      call_id: call.data.call_id,
    });
    expect(result.data.error).toBe("tool_error");
    expect(transport.raw.join("\n")).not.toContain("echo ");
  });

  it("permission-rejected with approvals off: only the tool events", async () => {
    const { transport } = await replay(fixtures.scenarios["permission-rejected"]!, { approvals: false });
    expect(kinds(transport.events)).toEqual(["mcp.call", "mcp.result"]);
  });

  it("model-error: model calls are not declared by the plugin (the gateway records them)", async () => {
    const { transport } = await replay(fixtures.scenarios["model-error"]!);
    expect(transport.events).toEqual([]);
  });

  it("agent id prefix is configurable", async () => {
    const { transport } = await replay(fixtures.scenarios.bash!, { agentId: "team-a" });
    expect(transport.events.every((e) => e.agent.id === "team-a/build" && e.agent.name === "OpenCode (build)")).toBe(true);
  });

  it("every fixture event is declared once, with known kinds", async () => {
    for (const lines of Object.values(fixtures.scenarios)) {
      const { transport } = await replay(lines);
      const ids = transport.events.filter((e) => e.kind.startsWith("mcp.")).map((e) => `${e.kind}:${e.data.call_id}`);
      expect(new Set(ids).size).toBe(ids.length);
      for (const e of transport.events) expect(["mcp.call", "mcp.result", "approval.requested", "approval.decided"]).toContain(e.kind);
    }
  });
});
