// SPDX-License-Identifier: Apache-2.0
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { DEFAULT_CONFIG, type HookConfig, loadConfig } from "../src/config.js";
import {
  check,
  cliHooksDir,
  defaultCliPath,
  documentsDir,
  defaultMcpSettings,
  detectClineVersion,
  fileMode,
  globalHooksDir,
  hookFileName,
  hookScript,
  hooksFor,
  install,
  isOurs,
  knownHooksDirs,
  MARKER,
  quotedStrings,
  stripSlashes,
  readMcpServers,
  uninstall,
} from "../src/install.js";
import { tempDir } from "./helpers.js";

function setup(config: Partial<HookConfig> = {}) {
  const dir = tempDir();
  const hooksDir = join(dir, "Documents", "Cline", "Hooks");
  const configPath = join(dir, "config", "cline-hooks.json");
  // Real files, so that check finds what the scripts run.
  const node = join(dir, "node");
  const cli = join(dir, "cli.js");
  writeFileSync(node, "");
  writeFileSync(cli, "");
  return { dir, hooksDir, configPath, node, cli, config: { ...DEFAULT_CONFIG, ...config } };
}

describe("hook files", () => {
  it("names and modes", () => {
    expect(hooksFor("post")).toEqual(["PostToolUse"]);
    expect(hooksFor("pre-and-post")).toEqual(["PreToolUse", "PostToolUse"]);
    expect(hookFileName("PreToolUse", "linux")).toBe("PreToolUse");
    expect(hookFileName("PreToolUse", "win32")).toBe("PreToolUse.ps1");
    expect(defaultCliPath()).toMatch(/cli\.js$/);
    expect(globalHooksDir({ HOME: "/h" }, "darwin")).toBe(join("/h", "Documents", "Cline", "Hooks"));
    expect(knownHooksDirs({ HOME: "/h", CLINE_DIR: "/c" }, "/p", "darwin")).toEqual(
      [join("/h", "Documents", "Cline", "Hooks"), join("/c", "hooks"), join("/p", ".clinerules", "hooks"), join("/p", ".cline", "hooks")],
    );
  });

  it("finds the Documents folder the way Cline for VS Code does", () => {
    const calls: string[] = [];
    const run = (cmd: string, args: string[]) => {
      calls.push([cmd, ...args].join(" "));
      return cmd === "xdg-user-dir" ? "/home/u" : "C:\\Users\\u\\OneDrive\\Documents";
    };
    expect(documentsDir({ HOME: "/home/u" }, "linux", run)).toBe("/home/u");
    expect(documentsDir({ USERPROFILE: "C:\\Users\\u" }, "win32", run)).toBe("C:\\Users\\u\\OneDrive\\Documents");
    expect(calls[0]).toBe("xdg-user-dir DOCUMENTS");
    expect(calls[1]).toMatch(/^powershell .*MyDocuments/);
    const failing = () => {
      throw new Error("no such command");
    };
    expect(documentsDir({ HOME: "/home/u" }, "linux", failing)).toBe(join("/home/u", "Documents"));
    expect(documentsDir({ HOME: "/home/u" }, "linux", () => "")).toBe(join("/home/u", "Documents"));
    expect(globalHooksDir({ HOME: "/home/u" }, "linux", run)).toBe(join("/home/u", "Cline", "Hooks"));
    expect(cliHooksDir({ HOME: "/home/u" })).toBe(join("/home/u", "Documents", "Cline", "Hooks"));
    expect(knownHooksDirs({ HOME: "/home/u" }, undefined, "linux", run)).toEqual([join("/home/u", "Cline", "Hooks"), join("/home/u", "Documents", "Cline", "Hooks"), join("/home/u", ".cline", "hooks")]);
    expect(documentsDir({ HOME: "/h" }, "linux")).toMatch(/./);
  });

  it("a POSIX script that execs Node with quoted paths", () => {
    const text = hookScript({ name: "PostToolUse", node: "/opt/my node/bin/node", cli: "/x/it's/cli.js", config: "/c.json", platform: "linux", version: "0.1.0" });
    expect(text.startsWith("#!/bin/sh\n")).toBe(true);
    expect(text).toContain(MARKER);
    expect(text).toContain(`exec '/opt/my node/bin/node' '/x/it'"'"'s/cli.js' hook --config '/c.json'`);
  });

  it("strips trailing slashes without a regular expression", () => {
    expect(stripSlashes("http://gw:8787///")).toBe("http://gw:8787");
    expect(stripSlashes("/")).toBe("");
    expect(stripSlashes("x")).toBe("x");
  });

  it("reads back the quoted paths in one pass", () => {
    expect(quotedStrings(`exec '/a b/node' '/x/it'"'"'s/cli.js' hook --config '/c.json'`)).toEqual(["/a b/node", "/x/it's/cli.js", "/c.json"]);
    expect(quotedStrings("  & 'C:\\it''s\\node.exe' 'unterminated")).toEqual(["C:\\it's\\node.exe", "unterminated"]);
    expect(quotedStrings("'" + "/".repeat(50_000))).toHaveLength(1);
  });

  it("a PowerShell script that passes the payload bytes through a file", () => {
    const text = hookScript({ name: "PreToolUse", node: "C:\\Program Files\\node.exe", cli: "C:\\it's\\cli.js", config: "C:\\c.json", platform: "win32", version: "0.1.0" });
    expect(text).toContain("[Console]::OpenStandardInput()");
    expect(text).toContain("& 'C:\\Program Files\\node.exe' 'C:\\it''s\\cli.js' hook --config 'C:\\c.json' --input-file $tmp");
    expect(text).toContain("\r\n");
  });
});

describe("install / uninstall", () => {
  it("writes the configuration (600) and the hooks (755), without a token", () => {
    const s = setup({ endpoint: "https://gw:8443", agentId: "cline-alice" });
    const result = install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: s.node, cli: s.cli, platform: "linux", version: "0.1.0" });
    expect(result.written).toEqual([join(s.hooksDir, "PostToolUse")]);
    expect(fileMode(s.configPath)).toBe(0o600);
    expect(fileMode(join(s.hooksDir, "PostToolUse"))).toBe(0o755);
    expect(loadConfig(s.configPath)).toMatchObject({ endpoint: "https://gw:8443", agentId: "cline-alice" });
    expect(isOurs(join(s.hooksDir, "PostToolUse"))).toBe(true);
    expect(existsSync(join(s.hooksDir, "PreToolUse"))).toBe(false);
  });

  it("switching modes adds or removes our PreToolUse", () => {
    const s = setup({ mode: "pre-and-post" });
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: s.node, cli: s.cli, platform: "linux", version: "0.1.0" });
    expect(existsSync(join(s.hooksDir, "PreToolUse"))).toBe(true);
    const r = install({ hooksDir: s.hooksDir, configPath: s.configPath, config: { ...s.config, mode: "post" }, node: s.node, cli: s.cli, platform: "linux", version: "0.1.0" });
    expect(r.removed).toEqual([join(s.hooksDir, "PreToolUse")]);
    expect(existsSync(join(s.hooksDir, "PreToolUse"))).toBe(false);
  });

  it("refuses to replace someone else's hook unless forced", () => {
    const s = setup();
    mkdirSync(s.hooksDir, { recursive: true });
    writeFileSync(join(s.hooksDir, "PostToolUse"), "#!/bin/sh\necho mine\n");
    expect(() => install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, platform: "linux", version: "0.1.0" })).toThrow("not written by");
    expect(existsSync(s.configPath)).toBe(false);
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: s.node, cli: s.cli, platform: "linux", version: "0.1.0", force: true });
    expect(isOurs(join(s.hooksDir, "PostToolUse"))).toBe(true);
    // uninstall never removes someone else's hook
    writeFileSync(join(s.hooksDir, "PreToolUse"), "#!/bin/sh\necho mine\n");
    const removed = uninstall({ hooksDir: s.hooksDir, configPath: s.configPath, platform: "linux" });
    expect(removed).toEqual([join(s.hooksDir, "PostToolUse"), s.configPath]);
    expect(existsSync(join(s.hooksDir, "PreToolUse"))).toBe(true);
  });

  it("dry run writes nothing; keep-config keeps the configuration", () => {
    const s = setup({ mode: "pre-and-post" });
    const r = install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, platform: "win32", version: "0.1.0", dryRun: true });
    expect(r.written).toEqual([join(s.hooksDir, "PreToolUse.ps1"), join(s.hooksDir, "PostToolUse.ps1")]);
    expect(existsSync(s.hooksDir)).toBe(false);
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: s.node, cli: s.cli, platform: "win32", version: "0.1.0" });
    expect(uninstall({ hooksDir: s.hooksDir, configPath: s.configPath, platform: "win32", dryRun: true })).toHaveLength(3);
    expect(uninstall({ hooksDir: s.hooksDir, configPath: s.configPath, platform: "win32", keepConfig: true })).toHaveLength(2);
    expect(existsSync(s.configPath)).toBe(true);
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: { ...s.config, mode: "post" }, node: s.node, cli: s.cli, platform: "win32", version: "0.1.0" });
    expect(install({ hooksDir: s.hooksDir, configPath: s.configPath, config: { ...s.config, mode: "post" }, platform: "win32", version: "0.1.0", dryRun: true }).removed).toEqual([]);
  });

  it("checks the token file before writing anything", () => {
    const s = setup();
    const token = join(s.dir, "token");
    writeFileSync(token, "t", { mode: 0o644 });
    chmodSync(token, 0o644);
    expect(() => install({ hooksDir: s.hooksDir, configPath: s.configPath, config: { ...s.config, tokenFile: token }, platform: "linux", version: "0.1.0" })).toThrow("chmod 600");
  });
});

describe("MCP settings", () => {
  it("reads both layouts and finds the routed servers", () => {
    const dir = tempDir();
    const file = join(dir, "cline_mcp_settings.json");
    writeFileSync(
      file,
      JSON.stringify({
        mcpServers: {
          wrapped: { command: "/usr/local/bin/undenia-gateway", args: ["mcp-stdio", "--server", "wrapped", "--", "npx", "x"] },
          wrappedExe: { transport: { type: "stdio", command: "C:\\bin\\undenia-gateway.exe", args: ["mcp-stdio"] } },
          plain: { transport: { type: "stdio", command: "npx", args: ["-y", "server"] }, disabled: true },
          remote: { type: "streamableHttp", url: "http://127.0.0.1:8787/mcp/remote", headers: { Authorization: "Bearer <gateway token>" } },
          elsewhere: { url: "https://mcp.example.com/mcp/x" },
          direct: { url: "https://mcp.example.com/sse" },
          broken: { url: "not a url" },
          odd: { foo: 1 },
          junk: 3,
        },
      }),
    );
    const servers = readMcpServers(file, "http://127.0.0.1:8787/");
    const by = Object.fromEntries(servers.map((s) => [s.name, s]));
    expect(by.wrapped).toMatchObject({ transport: "stdio", routed: true });
    expect(by.wrappedExe!.routed).toBe(true);
    expect(by.plain).toMatchObject({ routed: false, disabled: true });
    expect(by.remote).toMatchObject({ transport: "http", routed: true });
    expect(by.elsewhere!.routed).toBe(false);
    expect(readMcpServers(file).find((s) => s.name === "elsewhere")!.routed).toBe(true);
    expect(by.direct!.routed).toBe(false);
    expect(by.broken!.routed).toBe(false);
    expect(by.odd!.transport).toBe("unknown");
    writeFileSync(file, "{}");
    expect(readMcpServers(file)).toEqual([]);
  });

  it("finds the settings files that exist", () => {
    const dir = tempDir();
    const cli = join(dir, ".cline", "data", "settings");
    mkdirSync(cli, { recursive: true });
    writeFileSync(join(cli, "cline_mcp_settings.json"), "{}");
    expect(defaultMcpSettings({ HOME: dir }, "linux")).toEqual([join(cli, "cline_mcp_settings.json")]);
    const vscode = join(dir, ".config", "Code", "User", "globalStorage", "saoudrizwan.claude-dev", "settings");
    mkdirSync(vscode, { recursive: true });
    writeFileSync(join(vscode, "cline_mcp_settings.json"), "{}");
    expect(defaultMcpSettings({ HOME: dir }, "linux")).toHaveLength(2);
    expect(defaultMcpSettings({ HOME: dir }, "darwin")).toHaveLength(1);
    expect(defaultMcpSettings({ HOME: dir, APPDATA: join(dir, "AppData") }, "win32")).toHaveLength(1);
  });
});

describe("check", () => {
  it("passes on a fresh install and reports what is missing or broken", () => {
    const s = setup({ mode: "pre-and-post" });
    const env = { HOME: s.dir, UNDENIA_TOKEN: "t" };
    expect(check({ hooksDir: s.hooksDir, configPath: s.configPath, env, platform: "linux" }).problems[0]).toMatch(/configuration/);
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: s.node, cli: s.cli, platform: "linux", version: "0.1.0" });
    const ok = check({ hooksDir: s.hooksDir, configPath: s.configPath, env, platform: "linux" });
    expect(ok).toMatchObject({ ok: true, problems: [] });
    expect(ok.notes.join("\n")).toContain("UNDENIA_TOKEN");

    chmodSync(join(s.hooksDir, "PreToolUse"), 0o644);
    writeFileSync(join(s.hooksDir, "PostToolUse"), "#!/bin/sh\necho mine\n");
    const bad = check({ hooksDir: s.hooksDir, configPath: s.configPath, env, platform: "linux" });
    expect(bad.ok).toBe(false);
    expect(bad.problems.join("\n")).toMatch(/not executable[\s\S]*not written by/);
  });

  it("reports a moved Node.js, a missing hook and duplicates", () => {
    const s = setup();
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: join(s.dir, "gone-node"), cli: s.cli, platform: "linux", version: "0.1.0" });
    const project = join(s.dir, "proj");
    const dup = join(project, ".clinerules", "hooks");
    install({ hooksDir: dup, configPath: join(s.dir, "other.json"), config: s.config, node: s.node, cli: s.cli, platform: "linux", version: "0.1.0" });
    const r = check({ hooksDir: s.hooksDir, configPath: s.configPath, env: { HOME: s.dir }, platform: "linux", project, run: () => "" });
    expect(r.problems.join("\n")).toMatch(/gone-node, which does not exist/);
    expect(r.problems.join("\n")).toMatch(/would run both/);
    expect(r.notes.join("\n")).toContain("local sensor");
    const missing = check({ hooksDir: join(s.dir, "nowhere"), configPath: s.configPath, env: { HOME: s.dir }, platform: "linux" });
    expect(missing.problems.join("\n")).toMatch(/is missing/);
  });

  it("reports token problems", () => {
    const s = setup({ endpoint: "https://gw" });
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: s.node, cli: s.cli, platform: "win32", version: "0.1.0" });
    expect(check({ hooksDir: s.hooksDir, configPath: s.configPath, env: { HOME: s.dir }, platform: "win32" }).problems.join()).toMatch(/no token/);
    const token = join(s.dir, "token");
    writeFileSync(token, "");
    const withFile = { ...s.config, tokenFile: token };
    writeFileSync(s.configPath, JSON.stringify({ endpoint: "https://gw", token_file: token }));
    expect(check({ hooksDir: s.hooksDir, configPath: s.configPath, env: { HOME: s.dir }, platform: "win32" }).problems.join()).toMatch(/token file: the token file is empty/);
    writeFileSync(token, "tok", { mode: 0o600 });
    chmodSync(token, 0o600);
    expect(withFile.tokenFile).toBe(token);
    expect(check({ hooksDir: s.hooksDir, configPath: s.configPath, env: { HOME: s.dir }, platform: "win32" }).notes.join()).toContain(`token: ${token}`);
  });

  it("reports MCP servers and a provider that bypass the gateway", () => {
    const s = setup({ skipServers: ["wrapped"] });
    install({ hooksDir: s.hooksDir, configPath: s.configPath, config: s.config, node: s.node, cli: s.cli, platform: "linux", version: "0.1.0" });
    const mcp = join(s.dir, "mcp.json");
    writeFileSync(
      mcp,
      JSON.stringify({
        mcpServers: {
          wrapped: { command: "undenia-gateway", args: ["mcp-stdio"] },
          remote: { url: "http://gw:8787/mcp/remote" },
          direct: { command: "npx", args: [] },
          off: { command: "npx", disabled: true },
        },
      }),
    );
    const empty = join(s.dir, "empty.json");
    writeFileSync(empty, "{}");
    const broken = join(s.dir, "broken.json");
    writeFileSync(broken, "{");
    const providers = join(s.dir, "providers.json");
    writeFileSync(providers, JSON.stringify({ lastUsedProvider: "openai-compatible", providers: { "openai-compatible": { settings: { baseUrl: "https://api.example.com/v1" } } } }));
    const env = { HOME: s.dir, UNDENIA_TOKEN: "t" };
    const r = check({ hooksDir: s.hooksDir, configPath: s.configPath, env, platform: "linux", mcpSettings: [mcp, empty, broken, join(s.dir, "none.json")], providers, gateway: "http://gw:8787" });
    const text = r.problems.join("\n");
    expect(text).toMatch(/MCP server direct .* does not go through undenia-gateway/);
    expect(text).not.toMatch(/server off/);
    expect(text).toMatch(/broken.json: not valid JSON/);
    expect(text).toMatch(/none.json: ENOENT/);
    expect(text).toMatch(/current provider \(openai-compatible\) does not go through http:\/\/gw:8787/);
    expect(r.notes.join("\n")).toMatch(/remote goes through the gateway and is also declared/);
    expect(r.notes.join("\n")).toMatch(/empty.json: no MCP server/);

    writeFileSync(providers, JSON.stringify({ lastUsedProvider: "openai-compatible", providers: { "openai-compatible": { settings: { baseUrl: "http://gw:8787/openai/v1" } } } }));
    expect(check({ hooksDir: s.hooksDir, configPath: s.configPath, env, platform: "linux", providers, gateway: "http://gw:8787/" }).ok).toBe(true);
    writeFileSync(providers, "{");
    expect(check({ hooksDir: s.hooksDir, configPath: s.configPath, env, platform: "linux", providers, gateway: "http://gw:8787" }).problems.join()).toMatch(/not valid JSON/);
    writeFileSync(providers, "{}");
    expect(check({ hooksDir: s.hooksDir, configPath: s.configPath, env, platform: "linux", providers, gateway: "http://gw:8787" }).problems.join()).toMatch(/\(none\)/);
  });
});

describe("detectClineVersion", () => {
  it("reads the version, or gives up", () => {
    const dir = tempDir();
    const bin = join(dir, "cline");
    writeFileSync(bin, "#!/bin/sh\necho 'Cline CLI 3.0.77'\n", { mode: 0o755 });
    chmodSync(bin, 0o755);
    expect(detectClineVersion(bin)).toBe("3.0.77");
    expect(detectClineVersion(join(dir, "missing"))).toBeUndefined();
    writeFileSync(bin, "#!/bin/sh\necho no version\n");
    expect(detectClineVersion(bin)).toBeUndefined();
  });
});

describe("isOurs", () => {
  it("is false for unreadable or foreign files", () => {
    const dir = tempDir();
    expect(isOurs(join(dir, "none"))).toBe(false);
    writeFileSync(join(dir, "f"), "x");
    expect(isOurs(join(dir, "f"))).toBe(false);
    expect(readFileSync(join(dir, "f"), "utf8")).toBe("x");
  });
});
