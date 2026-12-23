// SPDX-License-Identifier: Apache-2.0
/**
 * `install`, `check` and `uninstall`: the hook files Cline discovers, and the
 * configuration they read.
 *
 * Cline runs one file per hook name and directory:
 *
 * - Cline for VS Code: `~/Documents/Cline/Hooks/` and `<workspace>/.clinerules/hooks/`;
 *   on Linux and macOS an executable file named exactly `PreToolUse` /
 *   `PostToolUse`, on Windows `PreToolUse.ps1` / `PostToolUse.ps1`.
 * - Cline CLI 3.x: the same directories, plus `~/.cline/hooks/`,
 *   `<workspace>/.cline/hooks/` and `--hooks-dir`; a file with no extension
 *   runs with its shebang, `.ps1` with PowerShell.
 *
 * The files written here hold absolute paths (Node.js, this package, the
 * configuration) and never a token.
 * @module
 */
import { execFileSync } from "node:child_process";
import { accessSync, chmodSync, constants, existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { configToJson, ConfigError, type Env, type HookConfig, loadConfig, readTokenFile } from "./config.js";
import type { Mode } from "./mapping.js";

export const MARKER = "undenia-cline-hooks";
export const HOOK_NAMES = ["PreToolUse", "PostToolUse"] as const;
export type HookName = (typeof HOOK_NAMES)[number];

/** The hooks a mode needs. */
export function hooksFor(mode: Mode): HookName[] {
  return mode === "post" ? ["PostToolUse"] : ["PreToolUse", "PostToolUse"];
}

/** The built CLI of this package (`dist/cli.js`). */
export function defaultCliPath(): string {
  const beside = fileURLToPath(new URL("./cli.js", import.meta.url));
  // From the sources (tests), the built file is in ../dist.
  return existsSync(beside) ? beside : fileURLToPath(new URL("../dist/cli.js", import.meta.url));
}

export type Runner = (cmd: string, args: string[], env: Env) => string;

const runCommand: Runner = (cmd, args, env) =>
  execFileSync(cmd, args, { encoding: "utf8", timeout: 10_000, env, stdio: ["ignore", "pipe", "ignore"] }).trim();

/**
 * The user's Documents folder as Cline for VS Code (and Cline CLI 2.x) finds
 * it: `xdg-user-dir DOCUMENTS` on Linux (which is the home directory itself
 * when no XDG user directories are configured), the shell's "My Documents" on
 * Windows, `~/Documents` otherwise or when the lookup fails.
 */
export function documentsDir(env: Env = process.env, platform: NodeJS.Platform = process.platform, run: Runner = runCommand): string {
  const fallback = join(env.HOME ?? env.USERPROFILE ?? homedir(), "Documents");
  try {
    const found =
      platform === "linux"
        ? run("xdg-user-dir", ["DOCUMENTS"], env)
        : platform === "win32"
          ? run("powershell", ["-NoProfile", "-Command", "[System.Environment]::GetFolderPath([System.Environment+SpecialFolder]::MyDocuments)"], env)
          : "";
    return found || fallback;
  } catch {
    return fallback;
  }
}

/** Cline for VS Code's global hooks directory (`<Documents>/Cline/Hooks`). */
export function globalHooksDir(env: Env = process.env, platform: NodeJS.Platform = process.platform, run: Runner = runCommand): string {
  return join(documentsDir(env, platform, run), "Cline", "Hooks");
}

/** Cline CLI 3.x's: always `~/Documents/Cline/Hooks` (and `~/.cline/hooks`). */
export function cliHooksDir(env: Env = process.env): string {
  return join(env.HOME ?? env.USERPROFILE ?? homedir(), "Documents", "Cline", "Hooks");
}

/** Every directory a Cline version may read hooks from, for duplicate checks. */
export function knownHooksDirs(env: Env = process.env, project?: string, platform: NodeJS.Platform = process.platform, run: Runner = runCommand): string[] {
  const home = env.HOME ?? env.USERPROFILE ?? homedir();
  const clineDir = env.CLINE_DIR?.trim() || join(home, ".cline");
  const dirs = [globalHooksDir(env, platform, run), cliHooksDir(env), join(clineDir, "hooks")];
  if (project) dirs.push(join(project, ".clinerules", "hooks"), join(project, ".cline", "hooks"));
  return [...new Set(dirs.map((d) => resolve(d)))];
}

export function hookFileName(name: HookName, platform: NodeJS.Platform): string {
  return platform === "win32" ? `${name}.ps1` : name;
}

function shq(text: string): string {
  return `'${text.replace(/'/g, `'"'"'`)}'`;
}

function psq(text: string): string {
  return `'${text.replace(/'/g, "''")}'`;
}

/** The content of one hook file. */
export function hookScript(o: { name: HookName; node: string; cli: string; config: string; platform: NodeJS.Platform; version: string }): string {
  if (o.platform === "win32") {
    // PowerShell would re-encode stdin as text: the payload bytes are passed through a temporary file.
    return [
      `# ${MARKER} ${o.version}: Undenia hook for Cline (${o.name}). Written by \`undenia-cline-hooks install\`; do not edit.`,
      "$ErrorActionPreference = 'SilentlyContinue'",
      "$tmp = [IO.Path]::GetTempFileName()",
      "try {",
      "  $stdin = [Console]::OpenStandardInput()",
      "  $file = [IO.File]::OpenWrite($tmp)",
      "  $stdin.CopyTo($file)",
      "  $file.Close()",
      `  & ${psq(o.node)} ${psq(o.cli)} hook --config ${psq(o.config)} --input-file $tmp`,
      "  if ($LASTEXITCODE -ne 0) { Write-Output '{\"cancel\":false}' }",
      "} catch { Write-Output '{\"cancel\":false}' } finally { Remove-Item -Force -ErrorAction SilentlyContinue $tmp }",
      "exit 0",
      "",
    ].join("\r\n");
  }
  return [
    "#!/bin/sh",
    `# ${MARKER} ${o.version}: Undenia hook for Cline (${o.name}). Written by \`undenia-cline-hooks install\`; do not edit.`,
    `exec ${shq(o.node)} ${shq(o.cli)} hook --config ${shq(o.config)}`,
    "",
  ].join("\n");
}

/** True when the file was written by this package. */
export function isOurs(path: string): boolean {
  try {
    return readFileSync(path, "utf8").slice(0, 512).includes(MARKER);
  } catch {
    return false;
  }
}

function atomicWrite(path: string, content: string, mode: number): void {
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.undenia-tmp`;
  writeFileSync(tmp, content, { mode });
  chmodSync(tmp, mode);
  renameSync(tmp, path);
}

/** `url` without its trailing slashes (no regular expression: the URL is user input). */
export function stripSlashes(url: string): string {
  let end = url.length;
  while (end > 0 && url[end - 1] === "/") end--;
  return url.slice(0, end);
}

// -- MCP settings ---------------------------------------------------------------

export interface McpServer {
  name: string;
  transport: "stdio" | "http" | "unknown";
  disabled: boolean;
  /** Routed through undenia-gateway: `mcp-stdio` wrapper or a URL at the gateway's `/mcp/`. */
  routed: boolean;
}

function asObj(v: unknown): Record<string, unknown> | undefined {
  return v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : undefined;
}

/**
 * The servers of a `cline_mcp_settings.json` (both layouts: the flat one of
 * Cline for VS Code and `undenia-gateway mcp-config`, and `transport: {...}`
 * written by Cline CLI 3.x).
 */
export function readMcpServers(path: string, gateway?: string): McpServer[] {
  const data = asObj(JSON.parse(readFileSync(path, "utf8")));
  const servers = asObj(data?.mcpServers) ?? {};
  return Object.entries(servers).map(([name, raw]) => {
    const entry = asObj(raw) ?? {};
    const t = asObj(entry.transport) ?? entry;
    const command = typeof t.command === "string" ? t.command : undefined;
    const args = Array.isArray(t.args) ? t.args.filter((a): a is string => typeof a === "string") : [];
    const url = typeof t.url === "string" ? t.url : undefined;
    const disabled = entry.disabled === true;
    if (command !== undefined) {
      const file = command.split(/[\\/]/).pop() ?? command;
      const routed = file.replace(/\.exe$/i, "") === "undenia-gateway" && args[0] === "mcp-stdio";
      return { name, transport: "stdio", disabled, routed };
    }
    if (url !== undefined) {
      let routed: boolean;
      try {
        const u = new URL(url);
        const parts = u.pathname.split("/").filter(Boolean);
        routed = parts.length >= 2 && parts[parts.length - 2] === "mcp" && (!gateway || url.startsWith(stripSlashes(gateway)));
      } catch {
        routed = false;
      }
      return { name, transport: "http", disabled, routed };
    }
    return { name, transport: "unknown", disabled, routed: false };
  });
}

/** Where Cline keeps its MCP settings on this machine (the files that exist). */
export function defaultMcpSettings(env: Env = process.env, platform: NodeJS.Platform = process.platform): string[] {
  const home = env.HOME ?? env.USERPROFILE ?? homedir();
  const clineDir = env.CLINE_DIR?.trim() || join(home, ".cline");
  const data = env.CLINE_DATA_DIR?.trim() || join(clineDir, "data");
  const candidates = [join(data, "settings", "cline_mcp_settings.json")];
  const ext = join("saoudrizwan.claude-dev", "settings", "cline_mcp_settings.json");
  if (platform === "darwin") candidates.push(join(home, "Library", "Application Support", "Code", "User", "globalStorage", ext));
  else if (platform === "win32" && env.APPDATA) candidates.push(join(env.APPDATA, "Code", "User", "globalStorage", ext));
  else candidates.push(join(env.XDG_CONFIG_HOME?.trim() || join(home, ".config"), "Code", "User", "globalStorage", ext));
  return candidates.filter((p) => existsSync(p));
}

// -- install ---------------------------------------------------------------------

export interface InstallOptions {
  hooksDir: string;
  configPath: string;
  config: HookConfig;
  node?: string;
  cli?: string;
  platform?: NodeJS.Platform;
  version: string;
  /** Replace hook files that were not written by this package. */
  force?: boolean;
  dryRun?: boolean;
}

export interface InstallResult {
  written: string[];
  removed: string[];
  config: string;
}

/** Write the configuration and the hook files. Refuses to replace a hook someone else wrote, unless `force`. */
export function install(o: InstallOptions): InstallResult {
  const platform = o.platform ?? process.platform;
  const node = o.node ?? process.execPath;
  const cli = o.cli ?? defaultCliPath();
  const wanted = hooksFor(o.config.mode);
  for (const name of wanted) {
    const path = join(o.hooksDir, hookFileName(name, platform));
    if (existsSync(path) && !isOurs(path) && !o.force) {
      throw new ConfigError(`${path} exists and was not written by ${MARKER}: Cline runs one ${name} hook per directory (use another directory, or --force to replace it)`);
    }
  }
  if (o.config.tokenFile) readTokenFile(o.config.tokenFile, platform);
  const result: InstallResult = { written: [], removed: [], config: o.configPath };
  if (!o.dryRun) atomicWrite(o.configPath, `${JSON.stringify(configToJson(o.config), null, 2)}\n`, 0o600);
  for (const name of HOOK_NAMES) {
    const path = join(o.hooksDir, hookFileName(name, platform));
    if (wanted.includes(name)) {
      if (!o.dryRun) atomicWrite(path, hookScript({ name, node, cli, config: o.configPath, platform, version: o.version }), 0o755);
      result.written.push(path);
    } else if (existsSync(path) && isOurs(path)) {
      // Switching from pre-and-post to post: our PreToolUse is no longer needed.
      if (!o.dryRun) rmSync(path, { force: true });
      result.removed.push(path);
    }
  }
  return result;
}

/** Remove our hook files (never someone else's) and, unless `keepConfig`, the configuration. */
export function uninstall(o: { hooksDir: string; configPath: string; platform?: NodeJS.Platform; keepConfig?: boolean; dryRun?: boolean }): string[] {
  const platform = o.platform ?? process.platform;
  const removed: string[] = [];
  for (const name of HOOK_NAMES) {
    const path = join(o.hooksDir, hookFileName(name, platform));
    if (existsSync(path) && isOurs(path)) {
      if (!o.dryRun) rmSync(path, { force: true });
      removed.push(path);
    }
  }
  if (!o.keepConfig && existsSync(o.configPath)) {
    if (!o.dryRun) rmSync(o.configPath, { force: true });
    removed.push(o.configPath);
  }
  return removed;
}

/** `cline --version` → `3.0.77`; undefined when it cannot be run. */
export function detectClineVersion(bin: string): string | undefined {
  try {
    const out = execFileSync(bin, ["--version"], { encoding: "utf8", timeout: 30_000, stdio: ["ignore", "pipe", "ignore"] });
    return /(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)/.exec(out)?.[1];
  } catch {
    return undefined;
  }
}

// -- check -----------------------------------------------------------------------

export interface CheckOptions {
  hooksDir: string;
  configPath: string;
  env?: Env;
  platform?: NodeJS.Platform;
  /** Workspace whose `.clinerules/hooks` and `.cline/hooks` are checked for duplicates. */
  project?: string;
  /** MCP settings files to check (servers not routed through the gateway are reported). */
  mcpSettings?: string[];
  /** Cline CLI `providers.json` whose current provider must point at the gateway. */
  providers?: string;
  gateway?: string;
  run?: Runner;
}

export interface CheckReport {
  ok: boolean;
  problems: string[];
  notes: string[];
}

/** The single-quoted strings of a hook file we wrote (POSIX `'"'"'` and PowerShell `''` escapes), in one pass. */
export function quotedStrings(text: string): string[] {
  const out: string[] = [];
  let i = 0;
  while (i < text.length) {
    if (text[i] !== "'") {
      i++;
      continue;
    }
    let value = "";
    i++;
    while (i < text.length) {
      const c = text[i]!;
      if (c !== "'") {
        value += c;
        i++;
      } else if (text[i + 1] === "'") {
        value += "'";
        i += 2;
      } else if (text.startsWith(`"'"'`, i + 1)) {
        value += "'";
        i += 5;
      } else {
        i++;
        break;
      }
    }
    out.push(value);
  }
  return out;
}

function scriptTargets(path: string): string[] {
  // The quoted paths of the command line (Node.js, cli.js, the configuration); not PowerShell's own strings.
  const line = readFileSync(path, "utf8")
    .split(/\r?\n/)
    .find((l) => l.startsWith("exec ") || l.trimStart().startsWith("& "));
  return line ? quotedStrings(line) : [];
}

/** Report everything that would stop events from being declared, or that bypasses the gateway. */
export function check(o: CheckOptions): CheckReport {
  const env = o.env ?? process.env;
  const platform = o.platform ?? process.platform;
  const problems: string[] = [];
  const notes: string[] = [];
  let config: HookConfig | undefined;
  try {
    config = loadConfig(o.configPath);
    notes.push(`configuration ${o.configPath}: mode ${config.mode}${config.strict ? " (strict)" : ""}, agent ${config.agentId}`);
  } catch (e) {
    problems.push(`configuration ${o.configPath}: ${(e as Error).message}`);
  }
  if (config) {
    try {
      if (env.UNDENIA_TOKEN?.trim()) notes.push("token: UNDENIA_TOKEN (Cline must be started with it in its environment)");
      else if (config.tokenFile) {
        readTokenFile(config.tokenFile, platform);
        notes.push(`token: ${config.tokenFile}`);
      } else if (!(env.UNDENIA_ENDPOINT ?? config.endpoint ?? "").startsWith("https://")) notes.push("token: none (local sensor)");
      else problems.push("no token: set UNDENIA_TOKEN in Cline's environment or install with --token-file");
    } catch (e) {
      problems.push(`token file: ${(e as Error).message}`);
    }
    for (const name of hooksFor(config.mode)) {
      const path = join(o.hooksDir, hookFileName(name, platform));
      if (!existsSync(path)) {
        problems.push(`${path} is missing (run install)`);
        continue;
      }
      if (!isOurs(path)) {
        problems.push(`${path} was not written by ${MARKER}`);
        continue;
      }
      if (platform !== "win32") {
        try {
          accessSync(path, constants.X_OK);
        } catch {
          problems.push(`${path} is not executable (Cline for VS Code skips it)`);
        }
      }
      for (const target of scriptTargets(path)) {
        if (!existsSync(target)) problems.push(`${path} runs ${target}, which does not exist (reinstall)`);
      }
      for (const dir of knownHooksDirs(env, o.project, platform, o.run)) {
        if (dir === resolve(o.hooksDir)) continue;
        const other = join(dir, hookFileName(name, platform));
        if (existsSync(other) && isOurs(other)) problems.push(`${other} also declares tool calls: Cline CLI would run both (keep one)`);
      }
    }
  }
  for (const file of o.mcpSettings ?? []) {
    try {
      const servers = readMcpServers(file, o.gateway);
      const skipped = new Set(config?.skipServers ?? []);
      for (const s of servers) {
        if (s.disabled) continue;
        if (!s.routed) problems.push(`MCP server ${s.name} (${file}) does not go through undenia-gateway: run \`undenia-gateway mcp-config --client cline --server ${s.name} ...\``);
        else if (!skipped.has(s.name)) notes.push(`MCP server ${s.name} goes through the gateway and is also declared by the hooks (reinstall to skip it)`);
      }
      if (servers.length === 0) notes.push(`${file}: no MCP server`);
    } catch (e) {
      problems.push(`${file}: ${(e as Error).name === "SyntaxError" ? "not valid JSON" : (e as Error).message}`);
    }
  }
  if (o.providers && o.gateway) {
    try {
      const data = asObj(JSON.parse(readFileSync(o.providers, "utf8")));
      const last = typeof data?.lastUsedProvider === "string" ? data.lastUsedProvider : undefined;
      const settings = asObj(asObj(asObj(data?.providers)?.[last ?? ""])?.settings);
      const baseUrl = typeof settings?.baseUrl === "string" ? settings.baseUrl : undefined;
      if (!baseUrl || !baseUrl.startsWith(stripSlashes(o.gateway))) {
        problems.push(`Cline's current provider (${last ?? "none"}) does not go through ${o.gateway}: run \`cline auth -p openai -k "$UNDENIA_TOKEN" -b ${stripSlashes(o.gateway)}/openai/v1 -m <model>\``);
      } else notes.push(`provider ${last} goes through the gateway`);
    } catch (e) {
      problems.push(`${o.providers}: ${(e as Error).name === "SyntaxError" ? "not valid JSON" : (e as Error).message}`);
    }
  }
  return { ok: problems.length === 0, problems, notes };
}

/** Size and mode of a file, for tests and `check` output. */
export function fileMode(path: string): number {
  return statSync(path).mode & 0o777;
}
