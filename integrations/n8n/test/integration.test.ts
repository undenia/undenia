// SPDX-License-Identifier: Apache-2.0
/**
 * Integration tests: the built Undenia node inside a real n8n (`n8n start`,
 * workflows run through their production webhooks), against fake gateways.
 * Skipped unless N8N_BIN points at an n8n launcher (CI installs the lowest,
 * the locked and the latest n8n). Build the package first (`pnpm build`).
 */
import { existsSync } from "node:fs";
import net from "node:net";
import { join } from "node:path";

import { contentSha256 } from "@undenia/sdk";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { startFakeGateway } from "./support/fake-gateway.mjs";
import { createInstance, n8nBin, n8nVersion, PKG_DIR } from "./support/n8n.mjs";
import { APPROVER_EMAIL, COMMUNITY_ARGS, COMMUNITY_RESULT, communityWorkflow, undeniaCredential } from "./support/workflows.mjs";

const TOKEN = "gateway-token-TEST-0074";
const enabled = n8nBin() !== null;

function freePort(): Promise<number> {
  return new Promise((resolve) => {
    const s = net.createServer();
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address() as net.AddressInfo;
      s.close(() => resolve(port));
    });
  });
}

describe.skipIf(!enabled)(`Undenia node in n8n ${n8nVersion() ?? ""}`, () => {
  let ok: Awaited<ReturnType<typeof startFakeGateway>>;
  let hang: Awaited<ReturnType<typeof startFakeGateway>>;
  let n8n: ReturnType<typeof createInstance>;

  beforeAll(async () => {
    if (!existsSync(join(PKG_DIR, "dist", "nodes", "Undenia", "Undenia.node.js"))) throw new Error("build the package first (pnpm build)");
    ok = await startFakeGateway({ token: TOKEN });
    hang = await startFakeGateway({ token: TOKEN, mode: "hang" });
    const down = `http://127.0.0.1:${await freePort()}`;
    n8n = createInstance({ extensions: [join(PKG_DIR, "dist")] });
    await n8n.importCredentials([
      undeniaCredential("UndCredOk000001", { url: ok.url, token: TOKEN }),
      undeniaCredential("UndCredDown0001", { url: down, token: TOKEN }),
      undeniaCredential("UndCredHang0001", { url: hang.url, token: TOKEN }),
    ]);
    const variants = [
      communityWorkflow({ name: "ok", id: "UndWfCommOk00001", credentialId: "UndCredOk000001" }),
      communityWorkflow({ name: "ok-strict", id: "UndWfCommOkStr01", credentialId: "UndCredOk000001", strict: true }),
      communityWorkflow({ name: "down", id: "UndWfCommDown001", credentialId: "UndCredDown0001" }),
      communityWorkflow({ name: "down-strict", id: "UndWfCommDownSt1", credentialId: "UndCredDown0001", strict: true }),
      communityWorkflow({ name: "hang", id: "UndWfCommHang001", credentialId: "UndCredHang0001" }),
    ];
    await n8n.importWorkflows(variants);
    await n8n.activate(variants.map((w) => w.id));
    await n8n.start(await freePort());
  });

  afterAll(async () => {
    await n8n.stop();
    await ok.close();
    await hang.close();
  });

  it("declares the tool call and the approval, hashes only", async () => {
    const r = await n8n.webhook("undenia-ok");
    expect(r.status).toBe(200);
    expect(JSON.parse(r.text)).toMatchObject({ undenia: { queued: true, events: 1 } });
    for (let i = 0; i < 50 && ok.events().length < 3; i++) await new Promise((res) => setTimeout(res, 100));
    const events = ok.events();
    expect(events.map((e: any) => e.kind)).toEqual(["mcp.call", "mcp.result", "approval.decided"]);
    const [call, result, approval] = events;
    expect(call.agent).toEqual({ id: "n8n-workflow-UndWfCommOk00001", name: "Undenia payment approval (ok)" });
    expect(call.data).toMatchObject({ server: "bank:http", tool: "send_payment", args_sha256: contentSha256(COMMUNITY_ARGS), node: "Declare payment" });
    expect(result.data.result_sha256).toBe(contentSha256(COMMUNITY_RESULT));
    expect(approval.data).toMatchObject({ action: "send_payment", decision: "approved", approver: "finance-manager", approver_sha256: contentSha256(APPROVER_EMAIL) });
    expect(approval.data.request_id).toBe(call.data.execution_id);
    const wire = JSON.stringify(ok.bodies);
    for (const s of [COMMUNITY_ARGS, COMMUNITY_RESULT, APPROVER_EMAIL, TOKEN]) expect(wire).not.toContain(s);
  });

  it("strict mode waits for the gateway and reports the recording", async () => {
    const before = ok.events().length;
    const r = await n8n.webhook("undenia-ok-strict");
    expect(r.status).toBe(200);
    expect(JSON.parse(r.text)).toMatchObject({ undenia: { recorded: true, events: 1 } });
    expect(ok.events().length).toBe(before + 3);
  });

  it("a gateway that is down does not break the workflow (default mode)", async () => {
    const r = await n8n.webhook("undenia-down");
    expect(r.status).toBe(200);
    expect(JSON.parse(r.text)).toMatchObject({ approver: APPROVER_EMAIL });
  });

  it("a stuck gateway does not slow the workflow (default mode)", async () => {
    const r = await n8n.webhook("undenia-hang");
    expect(r.status).toBe(200);
    expect(r.ms).toBeLessThan(1500);
  });

  it("strict mode stops the workflow when the evidence cannot be recorded", async () => {
    const r = await n8n.webhook("undenia-down-strict");
    expect(r.status).toBe(500);
    expect(ok.events().every((e: any) => e.data.node !== undefined)).toBe(true);
  });
});
