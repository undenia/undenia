// SPDX-License-Identifier: Apache-2.0
/**
 * Tests on the fixtures captured from real n8n runs (`e2e/run.mjs --capture`,
 * n8n 1.123 and 2.50): the gateway journal of every scenario and n8n's run
 * data of each execution. They pin what each route records (mapping table of
 * the design document) and check it against the content the run started from.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { contentSha256 } from "@undenia/sdk";
import { describe, expect, it } from "vitest";

import { toolCallEvents } from "../nodes/Undenia/evidence";
import { APPROVER_EMAIL, COMMUNITY_ARGS, COMMUNITY_RESULT, PROMPT, SYSTEM, TOOL_ERROR, TOOL_RESULT } from "./support/workflows.mjs";

const root = fileURLToPath(new URL("fixtures", import.meta.url));
const versions = readdirSync(root).filter((d) => d.startsWith("n8n-"));

const load = (dir: string, file: string): any => JSON.parse(readFileSync(join(root, dir, file), "utf8"));

describe.each(versions)("fixtures of %s", (dir) => {
  const { n8n, events } = load(dir, "events.json") as { n8n: string; events: any[] };
  const runData = (name: string): any => load(dir, join("run-data", `${name}.json`));
  const observed = events.filter((e) => e.data.source !== "declared");
  const declared = events.filter((e) => e.data.source === "declared");
  const fromNode = declared.filter((e) => e.data.sdk?.name === "n8n-nodes-undenia");
  const fromOtel = declared.filter((e) => e.data.convention === "gen_ai");

  it("holds no content, key or token in clear", () => {
    const text = JSON.stringify(events);
    for (const s of [PROMPT, SYSTEM, TOOL_RESULT, TOOL_ERROR, COMMUNITY_ARGS, COMMUNITY_RESULT, APPROVER_EMAIL, "carol", "MCP-RESULT-MARK", "ANSWER-MARK"]) {
      expect(text).not.toContain(s);
    }
  });

  it("model calls through the gateway: one observed request and response each, streamed and failed included", () => {
    const requests = observed.filter((e) => e.kind === "llm.request");
    const responses = observed.filter((e) => e.kind === "llm.response");
    expect(requests.length).toBe(12);
    expect(responses.map((e) => e.data.request_id).sort()).toEqual(requests.map((e) => e.data.request_id).sort());
    expect(new Set(requests.map((e) => e.data.endpoint))).toEqual(new Set(["/v1/responses", "/v1/chat/completions"]));
    expect(requests.some((e) => e.data.stream === true)).toBe(true);
    expect(responses.find((e) => e.data.status === 500)?.data.model).toBe("fail-model");
    for (const e of [...requests, ...responses]) expect(e.data.body_sha256).toMatch(/^[A-Za-z0-9_-]{43}$/);
  });

  it("MCP Client Tool through the gateway: observed calls with their status", () => {
    const results = observed.filter((e) => e.kind === "mcp.result");
    expect(observed.filter((e) => e.kind === "mcp.call").map((e) => e.data.tool).sort()).toEqual(["delete_notes", "search_notes"]);
    expect(results.map((e) => [e.data.server, e.data.tool, e.data.status]).sort()).toEqual([
      ["notes", "delete_notes", "tool_error"],
      ["notes", "search_notes", "ok"],
    ]);
  });

  it("the Undenia node: tool call and approval declared with hashes of what the workflow held", () => {
    expect(fromNode.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result", "approval.decided"]);
    const [call, result, approval] = fromNode;
    const payment = runData("community").runData.Payment[0].data.main[0][0].json;
    expect(call.data.args_sha256).toBe(contentSha256(payment.request));
    expect(result.data.result_sha256).toBe(contentSha256(payment.response));
    expect(approval.data.approver_sha256).toBe(contentSha256(payment.approver));
    expect(call.data.declared_agent_id).toBe("n8n-workflow-UndWfCommunity01");
    expect(approval.data.request_id).toBe(call.data.execution_id);
  });

  it("the Undenia node's members are the ones the mapping makes today", () => {
    const [[, data]] = toolCallEvents({ tool: "t", server: "s", callId: "c", args: 1, result: 2, events: "callOnly", isError: false, error: "" }, {
      workflowId: "w",
      workflowName: "",
      executionId: "1",
      node: "n",
    }) as [[string, Record<string, unknown>]];
    const added = ["declared_agent_id", "declared_id", "declared_time", "sdk", "source"];
    expect(Object.keys(fromNode[0].data).sort()).toEqual([...Object.keys(data), ...added].sort());
  });

  it("n8n's own traces (2.46 and later): agent tools declared without content", () => {
    if (!/^2\.(4[6-9]|[5-9]\d)/.test(n8n)) {
      expect(fromOtel).toEqual([]);
      return;
    }
    const tools = fromOtel.filter((e) => e.kind === "mcp.result");
    expect(tools.find((e) => e.data.tool === "lookup")?.data.server).toBe("n8n:local");
    expect(tools.find((e) => e.data.tool === "broken")?.data.error).toBe("NodeOperationError");
    for (const e of fromOtel) expect(e.data.declared_agent_id).toBe("n8n");
    expect(fromOtel.every((e) => e.data.body_missing === true || e.data.args_missing === true)).toBe(true);
  });

  it("n8n's run data holds the agents' tool arguments and results (what an external hook would see)", () => {
    const tool = runData("tool").runData.lookup[0];
    expect(tool.inputOverride.ai_tool[0][0].json.query).toContain("ARG-MARK-1104");
    expect(JSON.stringify(tool.data.ai_tool)).toContain(TOOL_RESULT);
    const failed = runData("tool-error").runData.broken[0];
    expect(JSON.stringify(failed.data.ai_tool)).toContain("TOOL-ERROR-MARK-8842");
    expect(runData("model-error").status).toBe("error");
  });
});
