// SPDX-License-Identifier: Apache-2.0
/**
 * The hook's configuration file (`cline-hooks.json`, written by
 * `undenia-cline-hooks install`, by default in `~/.config/undenia/`).
 *
 * The file never holds the token: it comes from `UNDENIA_TOKEN` in Cline's
 * environment or from a `token_file` readable by its owner only (Cline for
 * VS Code is usually started without the user's shell environment).
 * @module
 */
import { closeSync, fstatSync, openSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";

import { MODES, type Mode } from "./mapping.js";

export const CONFIG_FILE = "cline-hooks.json";
export const CONFIG_VERSION = 1;
export const DEFAULT_AGENT_ID = "cline";
export const DEFAULT_AGENT_NAME = "Cline";
export const DEFAULT_TIMEOUT_MS = 2000;
export const MAX_TIMEOUT_MS = 20_000;
const MAX_CONFIG_BYTES = 64 * 1024;
const MAX_TOKEN_BYTES = 16 * 1024;

export type Env = Record<string, string | undefined>;

/** The configuration problem: missing member, wrong type, unreadable file. */
export class ConfigError extends Error {
  override name = "ConfigError";
}

export interface HookConfig {
  /** `https://…`, `unix://…` or `pipe://…`; default `UNDENIA_ENDPOINT`, then the local sensor. */
  endpoint?: string | undefined;
  agentId: string;
  agentName: string;
  mode: Mode;
  /** Refuse (cancel) the task when the `mcp.call` is not accepted in time. Implies `pre-and-post`. */
  strict: boolean;
  /** MCP servers routed through the gateway: not declared again. */
  skipServers: string[];
  /** Cline version detected at install time (`via.version` when the payload has none). */
  clineVersion?: string | undefined;
  timeoutMs: number;
  tokenFile?: string | undefined;
  /** Directory of the log, the lost-event count and the pending calls. */
  stateDir?: string | undefined;
  /** Where `install` wrote the hook files (used by `check` and `uninstall`). */
  hooksDir?: string | undefined;
}

export const DEFAULT_CONFIG: HookConfig = {
  agentId: DEFAULT_AGENT_ID,
  agentName: DEFAULT_AGENT_NAME,
  mode: "post",
  strict: false,
  skipServers: [],
  timeoutMs: DEFAULT_TIMEOUT_MS,
};

function optStr(data: Record<string, unknown>, key: string): string | undefined {
  const value = data[key];
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "string" || !value.trim()) throw new ConfigError(`\`${key}\` must be a non-empty string`);
  return value.trim();
}

/** Validate the JSON object of `cline-hooks.json`. */
export function parseConfig(data: unknown): HookConfig {
  if (data === null || typeof data !== "object" || Array.isArray(data)) throw new ConfigError("the configuration must be a JSON object");
  const d = data as Record<string, unknown>;
  if ((d.v ?? CONFIG_VERSION) !== CONFIG_VERSION) throw new ConfigError("unsupported configuration version");
  const mode = d.mode ?? "post";
  if (typeof mode !== "string" || !(MODES as readonly string[]).includes(mode)) throw new ConfigError(`\`mode\` must be one of ${MODES.join(", ")}`);
  const strict = d.strict ?? false;
  if (typeof strict !== "boolean") throw new ConfigError("`strict` must be a boolean");
  const skip = d.skip_servers ?? [];
  if (!Array.isArray(skip) || !skip.every((s) => typeof s === "string" && s.length > 0)) {
    throw new ConfigError("`skip_servers` must be a list of MCP server names");
  }
  const timeout = d.timeout_ms ?? DEFAULT_TIMEOUT_MS;
  if (typeof timeout !== "number" || !Number.isFinite(timeout) || timeout <= 0 || timeout > MAX_TIMEOUT_MS) {
    throw new ConfigError(`\`timeout_ms\` must be a number of milliseconds in (0, ${MAX_TIMEOUT_MS}]`);
  }
  const endpoint = optStr(d, "endpoint");
  if (endpoint && !/^(https|unix|pipe):\/\//.test(endpoint)) throw new ConfigError("`endpoint` must start with https://, unix:// or pipe://");
  const stateDir = optStr(d, "state_dir");
  if (stateDir && !isAbsolute(stateDir)) throw new ConfigError("`state_dir` must be an absolute path");
  const hooksDir = optStr(d, "hooks_dir");
  if (hooksDir && !isAbsolute(hooksDir)) throw new ConfigError("`hooks_dir` must be an absolute path");
  return {
    endpoint,
    agentId: optStr(d, "agent_id") ?? DEFAULT_AGENT_ID,
    agentName: optStr(d, "agent_name") ?? DEFAULT_AGENT_NAME,
    mode: strict ? "pre-and-post" : (mode as Mode),
    strict,
    skipServers: [...new Set(skip as string[])],
    clineVersion: optStr(d, "cline_version"),
    timeoutMs: timeout,
    tokenFile: optStr(d, "token_file"),
    stateDir,
    hooksDir,
  };
}

/** The JSON written by `install` (keys in snake case, undefined members left out). */
export function configToJson(config: HookConfig): Record<string, unknown> {
  const out: Record<string, unknown> = {
    v: CONFIG_VERSION,
    endpoint: config.endpoint,
    agent_id: config.agentId,
    agent_name: config.agentName,
    mode: config.mode,
    strict: config.strict,
    skip_servers: config.skipServers,
    cline_version: config.clineVersion,
    timeout_ms: config.timeoutMs,
    token_file: config.tokenFile,
    state_dir: config.stateDir,
    hooks_dir: config.hooksDir,
  };
  return Object.fromEntries(Object.entries(out).filter(([, v]) => v !== undefined));
}

/** Read and validate a configuration file. */
export function loadConfig(path: string): HookConfig {
  let raw: Buffer;
  try {
    raw = readFileSync(path);
  } catch (e) {
    throw new ConfigError(`cannot read the configuration: ${(e as NodeJS.ErrnoException).code ?? "error"}`);
  }
  if (raw.length > MAX_CONFIG_BYTES) throw new ConfigError("the configuration is larger than 64 KiB");
  let data: unknown;
  try {
    data = JSON.parse(raw.toString("utf8"));
  } catch {
    throw new ConfigError("the configuration is not valid JSON");
  }
  return parseConfig(data);
}

/** The token in `path`; refused when the file is readable by others (POSIX). */
export function readTokenFile(path: string, platform: NodeJS.Platform = process.platform): string {
  // One open file: the checks and the read are about the same file.
  const fd = openSync(path, "r");
  try {
    const info = fstatSync(fd);
    if (platform !== "win32" && (info.mode & 0o077) !== 0) throw new ConfigError("the token file must be readable by its owner only (chmod 600)");
    if (info.size > MAX_TOKEN_BYTES) throw new ConfigError("the token file is too large");
    const token = readFileSync(fd, "utf8").trim();
    if (!token) throw new ConfigError("the token file is empty");
    return token;
  } finally {
    closeSync(fd);
  }
}

/** `UNDENIA_TOKEN` from the environment, else the token file, else undefined. */
export function resolveToken(config: HookConfig, env: Env): string | undefined {
  const token = env.UNDENIA_TOKEN?.trim();
  if (token) return token;
  if (config.tokenFile) return readTokenFile(config.tokenFile);
  return undefined;
}

/** `$XDG_CONFIG_HOME/undenia`, `%APPDATA%\undenia` or `~/.config/undenia`. */
export function defaultConfigDir(env: Env = process.env, platform: NodeJS.Platform = process.platform): string {
  const xdg = env.XDG_CONFIG_HOME?.trim();
  if (xdg && isAbsolute(xdg)) return join(xdg, "undenia");
  if (platform === "win32" && env.APPDATA) return join(env.APPDATA, "undenia");
  return join(env.HOME ?? homedir(), ".config", "undenia");
}

/** `$XDG_STATE_HOME/undenia`, `%LOCALAPPDATA%\undenia` or `~/.local/state/undenia`. */
export function defaultStateDir(env: Env = process.env, platform: NodeJS.Platform = process.platform): string {
  const xdg = env.XDG_STATE_HOME?.trim();
  if (xdg && isAbsolute(xdg)) return join(xdg, "undenia");
  if (platform === "win32" && env.LOCALAPPDATA) return join(env.LOCALAPPDATA, "undenia");
  return join(env.HOME ?? homedir(), ".local", "state", "undenia");
}

export function defaultConfigPath(env: Env = process.env, platform: NodeJS.Platform = process.platform): string {
  return join(defaultConfigDir(env, platform), CONFIG_FILE);
}
