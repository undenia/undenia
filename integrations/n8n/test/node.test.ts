// SPDX-License-Identifier: Apache-2.0
import { contentSha256 } from "@undenia/sdk";
import { beforeEach, describe, expect, it } from "vitest";

import { UndeniaApi } from "../credentials/UndeniaApi.credentials";
import { declaredUrl, deliver, MAX_BATCH, reason, stats } from "../nodes/Undenia/delivery";
import { envelope } from "../nodes/Undenia/evidence";
import { Undenia } from "../nodes/Undenia/Undenia.node";
import { fakeContext, sentEvents, tick } from "./helpers";

const toolParams = {
  resource: "toolCall",
  operation: "declare",
  tool: "send_payment",
  server: "bank:http",
  events: "callAndResult",
  args: "ARG pay carol",
  result: { status: "RESULT sent" },
  callId: "",
  isError: false,
};

const approvalParams = {
  resource: "approval",
  operation: "decide",
  action: "send_payment",
  requestId: "r-1",
  decision: "rejected",
  approverIdentity: "carol@example.com",
  approverRole: "finance",
};

beforeEach(() => {
  stats.sent = 0;
  stats.failed = 0;
  stats.lastError = "";
});

describe("Undenia node description", () => {
  it("is a regular node usable as a tool with the Undenia credential", () => {
    const d = new Undenia().description;
    expect(d.name).toBe("undenia");
    expect(d.inputs).toEqual(["main"]);
    expect(d.outputs).toEqual(["main"]);
    expect(d.usableAsTool).toBe(true);
    expect(d.credentials).toEqual([{ name: "undeniaApi", required: true }]);
    const names = new Set(d.properties.map((p) => p.name));
    for (const n of ["resource", "operation", "tool", "server", "args", "result", "action", "decision", "approverIdentity", "options"]) expect(names.has(n)).toBe(true);
  });

  it("credential sends the token as a Bearer header and tests with an empty batch", () => {
    const c = new UndeniaApi();
    expect(c.name).toBe("undeniaApi");
    expect(c.authenticate.properties.headers?.Authorization).toBe("=Bearer {{$credentials.token}}");
    expect(c.test.request).toMatchObject({ url: "/v1/declared", method: "POST", body: { events: [] } });
    const token = c.properties.find((p) => p.name === "token");
    expect(token?.typeOptions).toEqual({ password: true });
  });
});

describe("Undenia node, default mode (background)", () => {
  it("declares a tool call and passes the items through unchanged", async () => {
    const f = fakeContext({ items: [{ a: 1 }, { a: 2 }], params: toolParams });
    const [out] = await new Undenia().execute.call(f.ctx);
    expect(out).toEqual([
      { json: { a: 1 }, pairedItem: { item: 0 } },
      { json: { a: 2 }, pairedItem: { item: 1 } },
    ]);
    await tick();
    expect(f.credentialType).toEqual(["undeniaApi"]);
    expect(f.requests).toHaveLength(1);
    expect(f.requests[0]).toMatchObject({ url: "https://gateway.test:8787/v1/declared", method: "POST", timeout: 2000, skipSslCertificateValidation: false });
    const events = sentEvents(f.requests);
    expect(events.map((e) => e.kind)).toEqual(["mcp.call", "mcp.result", "mcp.call", "mcp.result"]);
    expect(events[1].data).toMatchObject({
      server: "bank:http",
      tool: "send_payment",
      args_sha256: contentSha256("ARG pay carol"),
      result_sha256: contentSha256({ status: "RESULT sent" }),
      workflow_id: "wf1",
      execution_id: "42",
      node: "Declare payment",
    });
    expect(events[0].data.call_id).toBe(events[1].data.call_id);
    expect(events[0].data.call_id).not.toBe(events[2].data.call_id);
    expect(events[0].agent).toEqual({ id: "n8n-workflow-wf1", name: "Payments" });
    expect(stats.sent).toBe(4);
  });

  it("declares approvals: request and decision", async () => {
    const f = fakeContext({ params: { ...approvalParams, operation: "request" } });
    await new Undenia().execute.call(f.ctx);
    const g = fakeContext({ params: approvalParams });
    await new Undenia().execute.call(g.ctx);
    await tick();
    const [req] = sentEvents(f.requests);
    const [dec] = sentEvents(g.requests);
    expect(req.kind).toBe("approval.requested");
    expect(req.data).toMatchObject({ request_id: "r-1", decision: "pending", approver: "finance" });
    expect(dec.kind).toBe("approval.decided");
    expect(dec.data).toMatchObject({ request_id: "r-1", decision: "rejected", approver_sha256: contentSha256("carol@example.com") });
  });

  it("declares a failed tool call with its error code, and a result-only event", async () => {
    const f = fakeContext({ params: { ...toolParams, isError: true, error: "HTTP_502" } });
    await new Undenia().execute.call(f.ctx);
    const g = fakeContext({ params: { ...toolParams, events: "callOnly", callId: "c-9", isError: true } });
    await new Undenia().execute.call(g.ctx);
    await tick();
    expect(sentEvents(f.requests)[1].data).toMatchObject({ is_error: true, error: "HTTP_502" });
    const callOnly = sentEvents(g.requests);
    expect(callOnly.map((e) => e.kind)).toEqual(["mcp.call"]);
    expect(callOnly[0].data.call_id).toBe("c-9");
  });

  it("returns at once and keeps the items when the gateway fails", async () => {
    let reject!: (e: unknown) => void;
    const f = fakeContext({ params: toolParams, send: () => new Promise((_, r) => (reject = r)) });
    const [out] = await new Undenia().execute.call(f.ctx);
    expect(out).toEqual([{ json: { hello: "world" }, pairedItem: { item: 0 } }]);
    reject(Object.assign(new Error("connect ECONNREFUSED 10.0.0.1:8787 token=abc"), { code: "ECONNREFUSED" }));
    await tick();
    await tick();
    expect(stats.failed).toBe(2);
    expect(stats.lastError).toBe("ECONNREFUSED");
    expect(f.warnings).toHaveLength(1);
    expect(f.warnings[0]).toContain("ECONNREFUSED");
    expect(f.warnings[0]).not.toContain("token");
  });

  it("returns at once when the gateway never answers", async () => {
    const f = fakeContext({ params: toolParams, send: () => new Promise(() => undefined) });
    const started = Date.now();
    await new Undenia().execute.call(f.ctx);
    expect(Date.now() - started).toBeLessThan(500);
  });

  it("adds the delivery status when asked", async () => {
    const f = fakeContext({ params: { ...toolParams, options: { includeStatus: true } } });
    const [out] = await new Undenia().execute.call(f.ctx);
    expect(out![0]!.json).toEqual({ hello: "world", undenia: { queued: true, events: 2 } });
  });

  it("uses the agent id, timeout and TLS settings given", async () => {
    const f = fakeContext({
      params: { ...toolParams, options: { agentId: "payments-bot", timeout: 500 } },
      credentials: { url: "https://gw.test/base/", token: "t", ignoreSslIssues: true },
    });
    await new Undenia().execute.call(f.ctx);
    await tick();
    expect(f.requests[0]).toMatchObject({ url: "https://gw.test/base/v1/declared", timeout: 500, skipSslCertificateValidation: true });
    expect(sentEvents(f.requests)[0].agent.id).toBe("payments-bot");
  });

  it("copes with odd parameter values and an unsaved workflow", async () => {
    const f = fakeContext({
      params: (name) => ({ ...toolParams, tool: 42, workflow: undefined } as Record<string, unknown>)[name],
      workflow: { id: undefined, name: undefined } as never,
      credentials: { token: "t" },
    });
    await new Undenia().execute.call(f.ctx);
    await tick();
    expect(f.requests).toHaveLength(0);
    expect(stats.lastError).toBe("invalid gateway URL");
  });
});

describe("Undenia node, strict mode", () => {
  it("waits for the gateway and reports the recording", async () => {
    const f = fakeContext({ params: { ...toolParams, options: { strict: true, includeStatus: true } } });
    const [out] = await new Undenia().execute.call(f.ctx);
    expect(f.requests).toHaveLength(1);
    expect(out![0]!.json.undenia).toEqual({ recorded: true, events: 2 });
  });

  it("fails the node when the gateway did not record the events", async () => {
    const f = fakeContext({ params: { ...toolParams, options: { strict: true } }, send: () => Promise.reject(Object.assign(new Error("x"), { httpCode: "503" })) });
    await expect(new Undenia().execute.call(f.ctx)).rejects.toThrow("Undenia gateway did not record the events: HTTP 503");
  });

  it("hands the error to the error output with Continue On Fail", async () => {
    const f = fakeContext({
      params: { ...toolParams, options: { strict: true } },
      continueOnFail: true,
      send: () => Promise.reject(new Error("boom")),
    });
    const [out] = await new Undenia().execute.call(f.ctx);
    expect(out).toEqual([{ json: { hello: "world", error: "Undenia gateway did not record the events: Error" }, pairedItem: { item: 0 } }]);
  });
});

describe("delivery", () => {
  const ctx = { workflowId: "w", workflowName: "", executionId: "1", node: "n" };

  it("builds the declared URL and refuses anything but http(s)", () => {
    expect(declaredUrl("https://gw:8787")).toBe("https://gw:8787/v1/declared");
    expect(declaredUrl("http://gw/prefix//")).toBe("http://gw/prefix/v1/declared");
    expect(declaredUrl("ftp://gw")).toBeNull();
    expect(declaredUrl("not a url")).toBeNull();
    expect(declaredUrl("https://user:pw@gw")).toBeNull();
  });

  it("gives short reasons without content", () => {
    expect(reason({ statusCode: 401 })).toBe("HTTP 401");
    expect(reason({ status: "429" })).toBe("HTTP 429");
    expect(reason({ code: "ETIMEDOUT" })).toBe("ETIMEDOUT");
    expect(reason({ cause: { code: "ECONNRESET" } })).toBe("ECONNRESET");
    expect(reason({ code: "has spaces and secrets" })).toBe("object");
    expect(reason(new RangeError("secret"))).toBe("RangeError");
    expect(reason(null)).toBe("object");
  });

  it("sends nothing for no event, and batches of at most 1,000", async () => {
    const sent: number[] = [];
    const send = async (r: { body?: unknown }) => {
      sent.push((JSON.parse(String(r.body)) as { events: unknown[] }).events.length);
    };
    expect(await deliver(send, [], { url: "https://gw", ignoreSslIssues: false, timeoutMs: 100 })).toEqual({ ok: true });
    const events = Array.from({ length: MAX_BATCH + 5 }, () => envelope("mcp.call", {}, ctx));
    expect(await deliver(send, events, { url: "https://gw", ignoreSslIssues: false, timeoutMs: 100 })).toEqual({ ok: true });
    expect(sent).toEqual([MAX_BATCH, 5]);
  });

  it("counts the events left when a batch fails", async () => {
    let n = 0;
    const send = async () => {
      if (n++ > 0) throw Object.assign(new Error(), { statusCode: 500 });
    };
    const events = Array.from({ length: MAX_BATCH + 5 }, () => envelope("mcp.call", {}, ctx));
    expect(await deliver(send, events, { url: "https://gw", ignoreSslIssues: false, timeoutMs: 100 })).toEqual({ ok: false, error: "HTTP 500" });
    expect(stats.failed).toBe(5);
    expect(stats.sent).toBe(MAX_BATCH);
  });
});
