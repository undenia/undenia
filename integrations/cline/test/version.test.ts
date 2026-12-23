// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import * as pkg from "../src/index.js";

describe("package", () => {
  it("VERSION matches package.json", () => {
    const json = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8")) as { version: string };
    expect(pkg.VERSION).toBe(json.version);
  });

  it("exports the public API", () => {
    for (const name of ["runHook", "buildEvents", "install", "check", "uninstall", "parseConfig", "hookScript", "LOCAL_SERVER"]) {
      expect(pkg).toHaveProperty(name);
    }
  });
});
