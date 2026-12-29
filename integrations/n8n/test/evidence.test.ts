// SPDX-License-Identifier: Apache-2.0
import { contentSha256 as sdkContentSha256, isUuidV7, validateTime } from "@undenia/sdk";
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import {
  approvalDecidedEvent,
  approvalRequestedEvent,
  batchBody,
  canonicalJson,
  CONNECTOR_NAME,
  CONNECTOR_VERSION,
  type Context,
  contentSha256,
  cut,
  envelope,
  errorName,
  formatTime,
  label,
  MAX_LABEL_BYTES,
  toJsonValue,
  toolCallEvents,
  uuid7,
} from "../nodes/Undenia/evidence";
import pkg from "../package.json";

const ctx: Context = { workflowId: "wf1", workflowName: "Payments", executionId: "42", node: "Declare payment" };

/** JSON values without lone surrogates (the SDK refuses them, the node replaces them). */
const jsonValue = fc.jsonValue({ maxDepth: 4 }).filter((v) => !/[\ud800-\udfff]/.test(JSON.stringify(v)));

describe("hashing", () => {
  it("matches @undenia/sdk contentSha256 on any JSON value", () => {
    fc.assert(
      fc.property(jsonValue, (v) => {
        expect(contentSha256(v)).toBe(sdkContentSha256(v));
      }),
      { numRuns: 300 },
    );
  });

  it("matches the SDK on strings, bytes, floats and nested objects", () => {
    for (const v of ["", "héllo €", { b: 1.5, a: [1, 2.25, -0, 1e21, "x"], c: { é: null, A: true } }, [1, "1", 1.0, 0.1]]) {
      expect(contentSha256(v)).toBe(sdkContentSha256(v));
    }
    const bytes = new Uint8Array([1, 2, 3]);
    expect(contentSha256(bytes)).toBe(sdkContentSha256(bytes));
  });

  it("hashes dates, undefined and other non-JSON values by their JSON form", () => {
    const when = new Date(Date.UTC(2026, 0, 2, 3, 4, 5));
    expect(contentSha256(when)).toBe(sdkContentSha256(when.toISOString()));
    expect(contentSha256(undefined)).toBe(sdkContentSha256(null));
    expect(contentSha256({ a: undefined, b: 1 })).toBe(sdkContentSha256({ b: 1 }));
    expect(contentSha256(() => 1)).toBe(sdkContentSha256(null));
    expect(contentSha256({ n: 10n })).toBe(sdkContentSha256({ n: "10" }));
    expect(toJsonValue("s")).toBe("s");
  });

  it("sorts members by UTF-16 code units (RFC 8785)", () => {
    expect(canonicalJson({ b: 1, a: 2, "\u00e9": 3, "\ud83d\ude00": 4, "\uff61": 5 })).toBe('{"a":2,"b":1,"é":3,"😀":4,"｡":5}');
  });

  it("replaces lone surrogates instead of failing", () => {
    expect(contentSha256("a\ud800b")).toBe(sdkContentSha256("a\ufffdb"));
  });
});

describe("identifiers, time and labels", () => {
  it("makes increasing UUID v7", () => {
    const ids = Array.from({ length: 50 }, () => uuid7(1_798_000_000_000));
    for (const id of ids) expect(isUuidV7(id)).toBe(true);
    expect([...ids].sort()).toEqual(ids);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("rolls the counter over into the next millisecond", () => {
    const ids = Array.from({ length: 5000 }, () => uuid7(1_798_000_000_001));
    expect([...ids].sort()).toEqual(ids);
  });

  it("formats SPEC §3 timestamps", () => {
    const t = formatTime(new Date(Date.UTC(2026, 11, 23, 8, 9, 10, 123)));
    expect(t).toBe("2026-12-23T08:09:10.123000000Z");
    expect(validateTime(t)).toBe(true);
    expect(validateTime(formatTime())).toBe(true);
  });

  it("cuts labels on character boundaries", () => {
    expect(cut("abc", 2)).toBe("ab");
    expect(cut("ééé", 3)).toBe("é");
    expect(cut("x".repeat(300))).toHaveLength(MAX_LABEL_BYTES);
    expect(label("  a  ")).toBe("a");
    expect(label(null)).toBe("");
    expect(label(undefined)).toBe("");
    expect(label(12)).toBe("12");
    expect(label({ a: 1 })).toBe('{"a":1}');
  });

  it("keeps error names, never messages", () => {
    expect(errorName(new TypeError("secret content"))).toBe("TypeError");
    const anonymous = new Error("x");
    anonymous.name = "";
    expect(errorName(anonymous)).toBe("Error");
    expect(errorName("boom")).toBe("string");
  });

  it("names itself with the package's own version", () => {
    expect(CONNECTOR_NAME).toBe(pkg.name);
    expect(CONNECTOR_VERSION).toBe(pkg.version);
  });
});

describe("tool calls", () => {
  const base = { tool: "send_payment", server: "bank:http", callId: "c1", args: { to: "carol" }, result: "sent", isError: false, error: "" };

  it("declares a call and its result with hashes only", () => {
    const [[k1, call], [k2, result]] = toolCallEvents({ ...base, events: "callAndResult" }, ctx) as [[string, any], [string, any]];
    expect(k1).toBe("mcp.call");
    expect(k2).toBe("mcp.result");
    expect(call).toEqual({
      workflow_id: "wf1",
      execution_id: "42",
      node: "Declare payment",
      via: { name: "n8n", version: "unknown" },
      server: "bank:http",
      tool: "send_payment",
      call_id: "c1",
      args_sha256: sdkContentSha256({ to: "carol" }),
    });
    expect(result).toEqual({ ...call, result_sha256: sdkContentSha256("sent") });
    expect(JSON.stringify([call, result])).not.toContain("carol");
  });

  it("declares the call alone or the result alone", () => {
    expect(toolCallEvents({ ...base, events: "callOnly" }, ctx).map(([k]) => k)).toEqual(["mcp.call"]);
    expect(toolCallEvents({ ...base, events: "resultOnly" }, ctx).map(([k]) => k)).toEqual(["mcp.result"]);
  });

  it("marks failures with a short error code", () => {
    const [, [, failed]] = toolCallEvents({ ...base, events: "callAndResult", isError: true, error: "HTTP_502" }, ctx) as [unknown, [string, any]];
    expect(failed.is_error).toBe(true);
    expect(failed.error).toBe("HTTP_502");
    const [, [, unnamed]] = toolCallEvents({ ...base, events: "callAndResult", isError: true, error: "" }, ctx) as [unknown, [string, any]];
    expect(unnamed.error).toBe("Error");
  });

  it("defaults the server to n8n:local and generates a call id", () => {
    const [[, call]] = toolCallEvents({ ...base, server: " ", callId: "", events: "callOnly" }, ctx) as [[string, any]];
    expect(call.server).toBe("n8n:local");
    expect(isUuidV7(call.call_id)).toBe(true);
  });
});

describe("approvals", () => {
  const input = { requestId: "r1", action: "send_payment", decision: "approved", approverIdentity: "  Carol@Example.com ", approverRole: "finance" };

  it("declares a request as pending", () => {
    const [kind, data] = approvalRequestedEvent(input, ctx);
    expect(kind).toBe("approval.requested");
    expect(data).toMatchObject({ request_id: "r1", action: "send_payment", approver: "finance", decision: "pending" });
  });

  it("hashes the approver identity, normalised, and never sends it", () => {
    const [kind, data] = approvalDecidedEvent(input, ctx);
    expect(kind).toBe("approval.decided");
    expect(data.decision).toBe("approved");
    expect(data.approver_sha256).toBe(sdkContentSha256("carol@example.com"));
    expect(JSON.stringify(data).toLowerCase()).not.toContain("carol@example.com");
  });

  it("hashes a structured identity as JSON and leaves the hash out when unknown", () => {
    expect(approvalDecidedEvent({ ...input, approverIdentity: { id: 7 } }, ctx)[1].approver_sha256).toBe(sdkContentSha256({ id: 7 }));
    expect(approvalDecidedEvent({ ...input, approverIdentity: "" }, ctx)[1]).not.toHaveProperty("approver_sha256");
    expect(approvalDecidedEvent({ ...input, approverIdentity: null }, ctx)[1]).not.toHaveProperty("approver_sha256");
  });

  it("falls back on the execution id, then a UUID, for the request id", () => {
    expect(approvalDecidedEvent({ ...input, requestId: "", decision: "" }, ctx)[1]).toMatchObject({ request_id: "42", decision: "approved" });
    const [, data] = approvalRequestedEvent({ ...input, requestId: "" }, { ...ctx, executionId: "" });
    expect(isUuidV7(data.request_id)).toBe(true);
    expect(isUuidV7(approvalDecidedEvent({ ...input, requestId: "" }, { ...ctx, executionId: "" })[1].request_id)).toBe(true);
  });
});

describe("envelopes", () => {
  it("wraps data in a declared envelope attributed to the workflow", () => {
    const when = new Date(Date.UTC(2026, 11, 23, 8, 0, 0));
    const e = envelope("mcp.call", { tool: "x" }, ctx, when);
    expect(e).toMatchObject({
      v: 1,
      type: "declared",
      time: "2026-12-23T08:00:00.000000000Z",
      kind: "mcp.call",
      agent: { id: "n8n-workflow-wf1", name: "Payments" },
      data: { tool: "x" },
      sdk: { name: "n8n-nodes-undenia", version: CONNECTOR_VERSION },
    });
    expect(isUuidV7(e.id)).toBe(true);
    expect(envelope("mcp.call", {}, { ...ctx, agentId: "payments-bot" }).agent.id).toBe("payments-bot");
    expect(envelope("mcp.call", {}, { ...ctx, workflowId: "" }).agent.id).toBe("n8n-workflow-unsaved");
    expect(JSON.parse(batchBody([e]))).toEqual({ events: [JSON.parse(JSON.stringify(e))] });
  });

  it("never writes data.source (reserved by the gateway)", () => {
    const all = [
      ...toolCallEvents({ tool: "t", server: "", callId: "", args: 1, result: 2, events: "callAndResult", isError: true, error: "E" }, ctx),
      approvalRequestedEvent({ requestId: "", action: "a", decision: "", approverIdentity: "x", approverRole: "" }, ctx),
    ];
    for (const [, data] of all) expect(data).not.toHaveProperty("source");
  });
});
