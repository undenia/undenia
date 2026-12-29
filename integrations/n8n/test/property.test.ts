// SPDX-License-Identifier: Apache-2.0
/**
 * Property: whatever content a workflow passes to the Undenia node (tool
 * arguments, results, approver identities), none of it appears in clear in
 * what the node sends to the gateway; only its SHA-256 does.
 */
import { contentSha256 } from "@undenia/sdk";
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { Undenia } from "../nodes/Undenia/Undenia.node";
import { fakeContext, sentEvents } from "./helpers";

/** Content markers: long enough not to appear by chance in ids, hashes or labels. */
const secret = fc.string({ minLength: 12, maxLength: 60 }).map((s) => `SECRET-${s}`);
const content = fc.oneof(
  secret,
  fc.record({ text: secret, n: fc.integer() }),
  fc.array(secret, { minLength: 1, maxLength: 3 }),
);

function texts(v: unknown): string[] {
  if (typeof v === "string") return [v];
  if (Array.isArray(v)) return v.flatMap(texts);
  if (v && typeof v === "object") return Object.values(v).flatMap(texts);
  return [];
}

describe("no content leaves n8n", () => {
  it("tool arguments and results are only hashed", async () => {
    await fc.assert(
      fc.asyncProperty(content, content, fc.constantFrom("callAndResult", "callOnly", "resultOnly"), async (args, result, events) => {
        const f = fakeContext({
          items: [{ payload: args }],
          params: { resource: "toolCall", operation: "declare", tool: "t", server: "s", events, args, result, isError: false, options: { strict: true } },
        });
        await new Undenia().execute.call(f.ctx);
        const wire = f.requests.map((r) => String(r.body)).join("\n");
        for (const t of [...texts(args), ...texts(result)]) expect(wire).not.toContain(t);
        const sent = sentEvents(f.requests);
        if (events !== "resultOnly") expect(sent[0].data.args_sha256).toBe(contentSha256(args));
        if (events !== "callOnly") expect(sent.at(-1).data.result_sha256).toBe(contentSha256(result));
      }),
      { numRuns: 100 },
    );
  });

  it("approver identities are only hashed", async () => {
    await fc.assert(
      fc.asyncProperty(secret, fc.constantFrom("request", "decide"), async (who, operation) => {
        const f = fakeContext({
          params: { resource: "approval", operation, action: "pay", requestId: "r", decision: "approved", approverIdentity: who, approverRole: "", options: { strict: true } },
        });
        await new Undenia().execute.call(f.ctx);
        const wire = f.requests.map((r) => String(r.body)).join("\n");
        expect(wire).not.toContain(who);
        expect(wire.toLowerCase()).not.toContain(who.trim().toLowerCase());
        expect(sentEvents(f.requests)[0].data.approver_sha256).toBe(contentSha256(who.trim().toLowerCase()));
      }),
      { numRuns: 100 },
    );
  });

  it("the gateway token never appears in the body", async () => {
    const token = "TOKEN-MARK-0000-not-a-real-token";
    const f = fakeContext({
      params: { resource: "toolCall", operation: "declare", tool: "t", args: "a", result: "r", options: { strict: true } },
      credentials: { url: "https://gw", token },
    });
    await new Undenia().execute.call(f.ctx);
    expect(JSON.stringify(f.requests)).not.toContain(token);
  });
});
