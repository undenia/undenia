// SPDX-License-Identifier: Apache-2.0
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { type Io, main } from "../src/cli.js";
import { ALLOW } from "../src/hook.js";
import { VERSION } from "../src/version.js";
import { sdkPost, tempDir } from "./helpers.js";

function io(env: Record<string, string | undefined>, stdin: Buffer | null = null, platform: NodeJS.Platform = "linux") {
  const out: string[] = [];
  const err: string[] = [];
  const value: Io = { out: (t) => out.push(t), err: (t) => err.push(t), env, platform, stdin: () => Promise.resolve(stdin) };
  return { io: value, out, err };
}

describe("cli", () => {
  it("help, version, unknown commands and options", async () => {
    let t = io({});
    expect(await main([], t.io)).toBe(2);
    expect(t.out[0]).toContain("usage:");
    expect(await main(["help"], t.io)).toBe(0);
    t = io({});
    expect(await main(["version"], t.io)).toBe(0);
    expect(t.out).toEqual([VERSION]);
    t = io({});
    expect(await main(["frobnicate"], t.io)).toBe(2);
    expect(t.err[0]).toContain("unknown command");
    t = io({});
    expect(await main(["install", "--nope"], t.io)).toBe(2);
    expect(await main(["install", "--help"], t.io)).toBe(0);
    t = io({ HOME: tempDir() });
    expect(await main(["install", "--mode", "sometimes"], t.io)).toBe(2);
  });

  it("install, check, uninstall in a fake home", async () => {
    const home = tempDir();
    const settings = join(home, ".cline", "data", "settings");
    mkdirSync(settings, { recursive: true });
    writeFileSync(join(settings, "cline_mcp_settings.json"), JSON.stringify({ mcpServers: { records: { command: "undenia-gateway", args: ["mcp-stdio"] } } }));
    writeFileSync(join(settings, "providers.json"), JSON.stringify({ lastUsedProvider: "openai-compatible", providers: { "openai-compatible": { settings: { baseUrl: "http://gw:8787/openai/v1" } } } }));
    const token = join(home, "token");
    writeFileSync(token, "tok", { mode: 0o600 });
    chmodSync(token, 0o600);
    // Cline for VS Code finds the Documents folder with xdg-user-dir on Linux.
    mkdirSync(join(home, ".config"), { recursive: true });
    writeFileSync(join(home, ".config", "user-dirs.dirs"), 'XDG_DOCUMENTS_DIR="$HOME/Documents"\n');
    const env = { HOME: home, PATH: process.env.PATH, XDG_CONFIG_HOME: join(home, ".config") };
    let t = io(env);
    expect(await main(["install", "--endpoint", "https://gw:8443", "--token-file", token, "--cline-version", "3.0.77", "--mode", "pre-and-post", "--timeout-ms", "1500", "--state-dir", join(home, "state")], t.io)).toBe(0);
    expect(t.out.join("\n")).toMatch(/not declared again: records/);
    expect(t.out.join("\n")).toMatch(/Cline 3\.0\.77; mode pre-and-post; agent cline/);
    const hooks = join(home, "Documents", "Cline", "Hooks");
    expect(existsSync(join(hooks, "PreToolUse"))).toBe(true);
    const config = JSON.parse(readFileSync(join(home, ".config", "undenia", "cline-hooks.json"), "utf8"));
    expect(config).toMatchObject({ endpoint: "https://gw:8443", token_file: token, skip_servers: ["records"], timeout_ms: 1500, cline_version: "3.0.77" });

    t = io(env);
    expect(await main(["check", "--gateway", "http://gw:8787"], t.io)).toBe(0);
    expect(t.out.at(-1)).toBe("all checks passed");

    t = io(env);
    expect(await main(["check", "--gateway", "http://elsewhere:1"], t.io)).toBe(1);
    expect(t.out.join("\n")).toMatch(/problem/);

    t = io(env);
    expect(await main(["uninstall"], t.io)).toBe(0);
    expect(t.out).toHaveLength(3);
    t = io(env);
    expect(await main(["uninstall"], t.io)).toBe(0);
    expect(t.out).toEqual(["nothing to remove"]);
  });

  it("install into a project, strict, dry run, record-routed, errors", async () => {
    const home = tempDir();
    const project = join(home, "proj");
    const env = { HOME: home, PATH: "" };
    let t = io(env);
    expect(await main(["install", "--project", project, "--strict", "--dry-run", "--record-routed", "--cline", join(home, "no-cline")], t.io)).toBe(0);
    expect(t.out.join("\n")).toMatch(/would write .*\.clinerules\/hooks\/PreToolUse/);
    expect(t.out.join("\n")).toMatch(/version unknown; mode pre-and-post \(strict\)/);
    expect(existsSync(join(project, ".clinerules"))).toBe(false);
    t = io(env);
    expect(await main(["install", "--hooks-dir", join(home, "h"), "--timeout-ms", "0"], t.io)).toBe(1);
    expect(t.err[0]).toContain("timeout_ms");
    mkdirSync(join(home, "h"), { recursive: true });
    writeFileSync(join(home, "h", "PostToolUse"), "mine");
    t = io(env);
    expect(await main(["install", "--hooks-dir", join(home, "h"), "--cline-version", "1.0.0"], t.io)).toBe(1);
    t = io(env);
    expect(await main(["install", "--hooks-dir", join(home, "h"), "--cline-version", "1.0.0", "--force"], t.io)).toBe(0);
    t = io(env);
    expect(await main(["uninstall", "--hooks-dir", join(home, "h"), "--keep-config", "--dry-run"], t.io)).toBe(0);
    expect(t.out[0]).toMatch(/removed .*PostToolUse/);
    // Without --hooks-dir, check and uninstall use the directory recorded by install.
    t = io(env);
    expect(await main(["check"], t.io)).toBe(0);
    expect(t.out.at(-1)).toBe("all checks passed");
    t = io({ ...env, CLINE_DIR: join(home, "c") });
    expect(await main(["check", "--hooks-dir", join(home, "h"), "--providers", join(home, "none.json")], t.io)).toBe(0);
  });

  it("hook: always prints a control line and exits 0", async () => {
    const dir = tempDir();
    const config = join(dir, "c.json");
    writeFileSync(config, JSON.stringify({ endpoint: "https://localhost:9", timeout_ms: 200, state_dir: dir }));
    let t = io({}, Buffer.from(JSON.stringify(sdkPost())));
    expect(await main(["hook", "--config", config], t.io)).toBe(0);
    expect(t.out).toEqual([ALLOW]);
    t = io({ XDG_STATE_HOME: dir }, null);
    expect(await main(["hook"], t.io)).toBe(0);
    expect(t.out).toEqual([ALLOW]);
    const input = join(dir, "in.json");
    writeFileSync(input, JSON.stringify({ hookName: "agent_start" }));
    t = io({ XDG_STATE_HOME: dir });
    expect(await main(["hook", "--input-file", input], t.io)).toBe(0);
    expect(t.out).toEqual([ALLOW]);
    t = io({ XDG_STATE_HOME: dir });
    expect(await main(["hook", "--input-file", join(dir, "missing")], t.io)).toBe(0);
    expect(t.out).toEqual([ALLOW]);
  });
});
