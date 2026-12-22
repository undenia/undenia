// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";

import { resolveOptions } from "../src/core.js";

describe("resolveOptions", () => {
  it("defaults", () => {
    expect(resolveOptions({}, {}, {})).toEqual({
      endpoint: undefined,
      token: undefined,
      agentId: "opencode",
      strict: false,
      strictTimeoutMs: 2000,
      approvals: true,
      approver: "local-user",
    });
  });
  it("environment", () => {
    const r = resolveOptions(
      {},
      {},
      {
        UNDENIA_ENDPOINT: "https://gw.example",
        UNDENIA_TOKEN: "tok",
        UNDENIA_OPENCODE_AGENT: "team",
        UNDENIA_OPENCODE_STRICT: "yes",
        UNDENIA_OPENCODE_STRICT_TIMEOUT: "0.5",
        UNDENIA_OPENCODE_APPROVALS: "off",
      },
    );
    expect(r).toMatchObject({ endpoint: "https://gw.example", token: "tok", agentId: "team", strict: true, strictTimeoutMs: 500, approvals: false });
  });
  it("opencode.json options win over the environment, programmatic options over both", () => {
    const env = { UNDENIA_OPENCODE_STRICT: "true", UNDENIA_OPENCODE_AGENT: "env" };
    expect(resolveOptions({}, { strict: false, agentId: "cfg", strictTimeout: 3, approver: "alice", endpoint: "unix:///x" }, env)).toMatchObject({
      strict: false,
      agentId: "cfg",
      strictTimeoutMs: 3000,
      approver: "alice",
      endpoint: "unix:///x",
    });
    expect(resolveOptions({ agentId: "code", strict: true, strictTimeoutMs: 10, approvals: false, approver: "b", endpoint: "e", token: "t" }, { agentId: "cfg" }, env)).toMatchObject({
      agentId: "code",
      strict: true,
      strictTimeoutMs: 10,
      token: "t",
    });
  });
  it("refuses a token in opencode.json", () => {
    expect(() => resolveOptions({}, { token: "x" }, {})).toThrow(/UNDENIA_TOKEN/);
  });
  it("refuses invalid values", () => {
    expect(() => resolveOptions({}, { strict: "maybe" }, {})).toThrow(RangeError);
    expect(() => resolveOptions({}, { strict: 1 }, {})).toThrow(RangeError);
    expect(() => resolveOptions({}, { agentId: 3 }, {})).toThrow(RangeError);
    expect(() => resolveOptions({}, { strictTimeout: 0 }, {})).toThrow(RangeError);
    expect(() => resolveOptions({}, { strictTimeout: "abc" }, {})).toThrow(RangeError);
    expect(() => resolveOptions({}, { strictTimeout: {} }, {})).toThrow(RangeError);
    expect(() => resolveOptions({}, {}, { UNDENIA_OPENCODE_STRICT_TIMEOUT: "120" })).toThrow(RangeError);
    expect(() => resolveOptions({ strictTimeoutMs: -1 }, {}, {})).toThrow(RangeError);
  });
  it("empty strings mean unset", () => {
    expect(resolveOptions({}, { agentId: "", endpoint: null }, { UNDENIA_OPENCODE_STRICT: "", UNDENIA_OPENCODE_STRICT_TIMEOUT: "" })).toMatchObject({
      agentId: "opencode",
      strict: false,
      strictTimeoutMs: 2000,
    });
  });
  it("cuts long agent ids", () => {
    expect(resolveOptions({ agentId: "a".repeat(500) }, {}, {}).agentId).toHaveLength(200);
  });
});
