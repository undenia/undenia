// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { CONFIG_JSON_SCHEMA, configSchema, DEFAULT_STRICT_TIMEOUT_MS, parseConfig } from "../src/config.js";

const root = join(import.meta.dirname, "..");
const manifest = JSON.parse(readFileSync(join(root, "openclaw.plugin.json"), "utf8"));
const pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));

describe("manifest and package metadata", () => {
  it("the manifest schema is the one the plugin validates with", () => {
    expect(manifest.configSchema).toEqual(JSON.parse(JSON.stringify(CONFIG_JSON_SCHEMA)));
  });

  it("ids, versions and the OpenClaw entry point agree", () => {
    expect(manifest.id).toBe("undenia");
    expect(manifest.version).toBe(pkg.version);
    expect(manifest.contracts.conversationAccess).toEqual(["read"]);
    expect(pkg.openclaw.extensions).toEqual(["./dist/index.js"]);
    expect(pkg.openclaw.install.minHostVersion).toBe(pkg.openclaw.compat.pluginApi);
    expect(pkg.files).toContain("openclaw.plugin.json");
    for (const key of Object.keys(manifest.uiHints)) expect(CONFIG_JSON_SCHEMA.properties).toHaveProperty(key);
  });
});

describe("parseConfig", () => {
  it("applies the defaults", () => {
    const r = parseConfig(undefined);
    expect(r).toEqual({
      success: true,
      data: {
        endpoint: undefined,
        token: undefined,
        strict: false,
        strictTimeoutMs: DEFAULT_STRICT_TIMEOUT_MS,
        agentId: undefined,
        recordModelCalls: true,
        recordToolCalls: true,
        queueSize: 1000,
        timeoutMs: undefined,
      },
    });
    expect(parseConfig(null).success).toBe(true);
    expect(parseConfig({}).success).toBe(true);
  });

  it("reads every setting", () => {
    const r = parseConfig({
      endpoint: "https://gw.example.com",
      token: "t",
      strict: true,
      strictTimeoutMs: 500,
      agentId: "ops",
      recordModelCalls: false,
      recordToolCalls: true,
      queueSize: 10,
      timeoutMs: 1000,
    });
    expect(r.success && r.data).toMatchObject({ endpoint: "https://gw.example.com", token: "t", strict: true, strictTimeoutMs: 500, agentId: "ops", recordModelCalls: false, queueSize: 10, timeoutMs: 1000 });
  });

  it("falls back to UNDENIA_OPENCLAW_STRICT and UNDENIA_OPENCLAW_AGENT_ID", () => {
    const r = parseConfig({}, { UNDENIA_OPENCLAW_STRICT: "Yes", UNDENIA_OPENCLAW_AGENT_ID: " bot " });
    expect(r.success && r.data.strict).toBe(true);
    expect(r.success && r.data.agentId).toBe("bot");
    const off = parseConfig({}, { UNDENIA_OPENCLAW_STRICT: "off" });
    expect(off.success && off.data.strict).toBe(false);
    const junk = parseConfig({}, { UNDENIA_OPENCLAW_STRICT: "maybe", UNDENIA_OPENCLAW_AGENT_ID: "  " });
    expect(junk.success && junk.data).toMatchObject({ strict: false, agentId: undefined });
    const explicit = parseConfig({ strict: false }, { UNDENIA_OPENCLAW_STRICT: "1" });
    expect(explicit.success && explicit.data.strict).toBe(false);
  });

  it.each([
    [[], "expected a config object"],
    ["x", "expected a config object"],
    [{ nope: 1 }, "unknown setting"],
    [{ endpoint: 3 }, "expected a string"],
    [{ endpoint: "http://gw" }, "must start with"],
    [{ agentId: "" }, "must not be empty"],
    [{ agentId: "x".repeat(257) }, "at most 256"],
    [{ strict: "yes" }, "expected true or false"],
    [{ strictTimeoutMs: 1.5 }, "expected an integer"],
    [{ strictTimeoutMs: 20_000 }, "between 100 and 14000"],
    [{ queueSize: 0 }, "between 1 and 1000000"],
    [{ strict: true, recordToolCalls: false }, "strict mode needs recordToolCalls"],
  ])("rejects %j", (raw, message) => {
    const r = parseConfig(raw);
    expect(r.success).toBe(false);
    if (!r.success) expect(r.error.issues.map((i) => i.message).join(" ")).toContain(message);
  });

  it("accepts the endpoint forms of the SDK", () => {
    for (const endpoint of ["unix:///run/undenia/sdk.sock", "pipe://undenia-sdk", "https://gw:8443", "\\\\.\\pipe\\undenia-sdk"]) {
      expect(parseConfig({ endpoint }).success).toBe(true);
    }
  });

  it("ignores undefined members", () => {
    expect(parseConfig({ token: undefined }).success).toBe(true);
  });
});

describe("configSchema (handed to definePluginEntry)", () => {
  it("keeps the raw object on success and reports issues on failure", () => {
    expect(configSchema.safeParse({ strict: true })).toEqual({ success: true, data: { strict: true } });
    const bad = configSchema.safeParse({ strict: 1 });
    expect(bad.success).toBe(false);
    expect(configSchema.jsonSchema).toBe(CONFIG_JSON_SCHEMA);
  });
});
