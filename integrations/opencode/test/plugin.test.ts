// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";

import { describe, expect, it, vi } from "vitest";

import * as entry from "../src/index.js";
import { VERSION } from "../src/core.js";

describe("plugin entry point", () => {
  it("exports the plugin function only (OpenCode 1.x calls every exported function)", () => {
    const fns = Object.entries(entry).filter(([, v]) => typeof v === "function");
    expect(new Set(fns.map(([, v]) => v)).size).toBe(1);
    expect(entry.default).toBe(entry.UndeniaPlugin);
  });

  it("returns the hooks", async () => {
    const hooks = await entry.UndeniaPlugin({} as never, { agentId: "x" });
    expect(Object.keys(hooks).sort()).toEqual(
      ["chat.message", "chat.params", "config", "dispose", "event", "permission.ask", "tool.execute.after", "tool.execute.before"].sort(),
    );
    await hooks.dispose?.();
    const noOptions = await entry.UndeniaPlugin({} as never);
    await noOptions.dispose?.();
  });

  it("a misconfiguration disables the plugin without breaking OpenCode", async () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const hooks = await entry.UndeniaPlugin({} as never, { token: "nope" });
    expect(hooks).toEqual({});
    expect(spy.mock.calls[0]![0]).toMatch(/opencode-undenia: disabled: .*UNDENIA_TOKEN/);
    expect(spy.mock.calls[0]![0]).not.toContain("nope");
    const hooks2 = await entry.UndeniaPlugin({} as never, { strict: "perhaps" });
    expect(hooks2).toEqual({});
    spy.mockRestore();
  });

  it("VERSION matches package.json", () => {
    const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8")) as { version: string };
    expect(VERSION).toBe(pkg.version);
  });
});
