// SPDX-License-Identifier: Apache-2.0
import { chmodSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import {
  ConfigError,
  configToJson,
  DEFAULT_CONFIG,
  defaultConfigDir,
  defaultConfigPath,
  defaultStateDir,
  loadConfig,
  parseConfig,
  readTokenFile,
  resolveToken,
} from "../src/config.js";
import { tempDir } from "./helpers.js";

describe("parseConfig", () => {
  it("applies defaults", () => {
    expect(parseConfig({})).toEqual({ ...DEFAULT_CONFIG, endpoint: undefined, clineVersion: undefined, tokenFile: undefined, stateDir: undefined, hooksDir: undefined });
  });

  it("round-trips through configToJson", () => {
    const config = parseConfig({
      endpoint: "https://gw.example:8443",
      agent_id: "cline-alice",
      agent_name: "Cline (Alice)",
      mode: "pre-and-post",
      skip_servers: ["records", "records"],
      cline_version: "3.0.77",
      timeout_ms: 1500,
      token_file: "/etc/undenia/token",
      state_dir: "/var/lib/undenia",
      hooks_dir: "/home/u/.cline/hooks",
    });
    expect(config.skipServers).toEqual(["records"]);
    expect(parseConfig(configToJson(config))).toEqual(config);
    expect(configToJson(DEFAULT_CONFIG)).not.toHaveProperty("endpoint");
  });

  it("strict implies pre-and-post", () => {
    expect(parseConfig({ strict: true, mode: "post" })).toMatchObject({ strict: true, mode: "pre-and-post" });
  });

  it.each([
    [null, "JSON object"],
    [[], "JSON object"],
    [{ v: 2 }, "version"],
    [{ mode: "always" }, "mode"],
    [{ strict: "yes" }, "strict"],
    [{ skip_servers: "records" }, "skip_servers"],
    [{ skip_servers: [""] }, "skip_servers"],
    [{ timeout_ms: 0 }, "timeout_ms"],
    [{ timeout_ms: 60_000 }, "timeout_ms"],
    [{ timeout_ms: "2" }, "timeout_ms"],
    [{ endpoint: "http://gw" }, "endpoint"],
    [{ endpoint: "" }, "endpoint"],
    [{ agent_id: 3 }, "agent_id"],
    [{ state_dir: "relative/dir" }, "state_dir"],
    [{ hooks_dir: "relative/dir" }, "hooks_dir"],
  ])("refuses %j", (data, word) => {
    expect(() => parseConfig(data)).toThrow(ConfigError);
    expect(() => parseConfig(data)).toThrow(word);
  });
});

describe("loadConfig", () => {
  it("reads a file and reports problems without content", () => {
    const dir = tempDir();
    const path = join(dir, "c.json");
    writeFileSync(path, JSON.stringify({ agent_id: "x" }));
    expect(loadConfig(path).agentId).toBe("x");
    writeFileSync(path, "{not json");
    expect(() => loadConfig(path)).toThrow("not valid JSON");
    writeFileSync(path, " ".repeat(70 * 1024));
    expect(() => loadConfig(path)).toThrow("64 KiB");
    expect(() => loadConfig(join(dir, "missing.json"))).toThrow("ENOENT");
  });
});

describe("token", () => {
  it("prefers UNDENIA_TOKEN, then the token file", () => {
    const dir = tempDir();
    const file = join(dir, "token");
    writeFileSync(file, " file-token-value \n", { mode: 0o600 });
    const config = { ...DEFAULT_CONFIG, tokenFile: file };
    expect(resolveToken(config, { UNDENIA_TOKEN: " env-token " })).toBe("env-token");
    expect(resolveToken(config, {})).toBe("file-token-value");
    expect(resolveToken(DEFAULT_CONFIG, {})).toBeUndefined();
  });

  it("refuses a token file others can read, an empty one, a huge one", () => {
    const dir = tempDir();
    const file = join(dir, "token");
    writeFileSync(file, "t", { mode: 0o644 });
    chmodSync(file, 0o644);
    expect(() => readTokenFile(file, "linux")).toThrow("chmod 600");
    expect(readTokenFile(file, "win32")).toBe("t");
    chmodSync(file, 0o600);
    writeFileSync(file, "  \n");
    expect(() => readTokenFile(file, "linux")).toThrow("empty");
    writeFileSync(file, "x".repeat(20_000));
    expect(() => readTokenFile(file, "linux")).toThrow("too large");
  });
});

describe("default locations", () => {
  it("follows XDG, then the platform, then the home directory", () => {
    expect(defaultConfigDir({ XDG_CONFIG_HOME: "/x" }, "linux")).toBe(join("/x", "undenia"));
    expect(defaultConfigDir({ XDG_CONFIG_HOME: "rel", HOME: "/h" }, "linux")).toBe(join("/h", ".config", "undenia"));
    expect(defaultConfigDir({ APPDATA: "C:\\AppData", HOME: "/h" }, "win32")).toBe(join("C:\\AppData", "undenia"));
    expect(defaultConfigPath({ HOME: "/h" }, "darwin")).toBe(join("/h", ".config", "undenia", "cline-hooks.json"));
    expect(defaultStateDir({ XDG_STATE_HOME: "/s" }, "linux")).toBe(join("/s", "undenia"));
    expect(defaultStateDir({ LOCALAPPDATA: "C:\\Local", HOME: "/h" }, "win32")).toBe(join("C:\\Local", "undenia"));
    expect(defaultStateDir({ HOME: "/h" }, "linux")).toBe(join("/h", ".local", "state", "undenia"));
    expect(defaultStateDir({}, "linux")).toMatch(/undenia$/);
    expect(defaultConfigDir({}, "linux")).toMatch(/undenia$/);
  });
});
