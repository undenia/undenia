// SPDX-License-Identifier: Apache-2.0
/**
 * Connector options: plugin options from `opencode.json`, then environment
 * variables, then defaults. The gateway token is read from the environment
 * only (`UNDENIA_TOKEN`), never from `opencode.json`, which is often committed.
 * @module
 */
import type { Transport } from "@undenia/sdk";

/** Options accepted by {@link createConnector}. */
export interface UndeniaOptions {
  /** `unix://…`, `pipe://…` or `https://…`; default `UNDENIA_ENDPOINT`, then the local sensor. */
  endpoint?: string;
  /** Gateway bearer token; default `UNDENIA_TOKEN`. Not read from `opencode.json`. */
  token?: string;
  /** Prefix of the claimed agent id; the OpenCode agent name is appended (`opencode/build`). Default `opencode`. */
  agentId?: string;
  /** Refuse a tool call when its `mcp.call` is not accepted by Undenia in time. Default false. */
  strict?: boolean;
  /** Strict mode: how long to wait for Undenia, in milliseconds. Default 2000. */
  strictTimeoutMs?: number;
  /** Declare OpenCode permission prompts as `approval.requested` / `approval.decided`. Default true. */
  approvals?: boolean;
  /** `approver` written in `approval.decided`. Default `local-user`. */
  approver?: string;
  /** Called with a short message on every connector error. Never receives content. */
  onError?: (message: string) => void;
  /** Injected transport (tests, other runtimes). */
  transport?: Transport;
  /** Injected transport for strict mode; default: built like the main one, with `strictTimeoutMs`. */
  strictTransport?: Transport;
  /** SDK queue size per agent. Default 1000. */
  queueSize?: number;
  /** SDK flush interval in milliseconds. Default 500. */
  flushIntervalMs?: number;
}

/** Options after defaults are applied. */
export interface ResolvedOptions {
  endpoint: string | undefined;
  token: string | undefined;
  agentId: string;
  strict: boolean;
  strictTimeoutMs: number;
  approvals: boolean;
  approver: string;
}

const TRUE = new Set(["1", "true", "yes", "on"]);
const FALSE = new Set(["0", "false", "no", "off", ""]);

function parseBool(value: unknown, name: string): boolean | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value === "boolean") return value;
  if (typeof value === "string") {
    const v = value.trim().toLowerCase();
    if (TRUE.has(v)) return true;
    if (FALSE.has(v)) return false;
  }
  throw new RangeError(`${name} must be a boolean`);
}

function parseString(value: unknown, name: string): string | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  if (typeof value !== "string") throw new RangeError(`${name} must be a string`);
  return value;
}

function parseSeconds(value: unknown, name: string): number | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  if (!Number.isFinite(n) || n <= 0 || n > 60) throw new RangeError(`${name} must be a number of seconds between 0 and 60`);
  return Math.round(n * 1000);
}

/** Members of `opencode.json` plugin options that are understood. */
export const CONFIG_KEYS = ["endpoint", "agentId", "strict", "strictTimeout", "approvals", "approver"] as const;

/**
 * Merge, in order of precedence: programmatic options, plugin options from
 * `opencode.json`, environment variables, defaults. Throws `RangeError` on an
 * invalid value: a misconfiguration is reported once at start-up.
 */
export function resolveOptions(
  options: UndeniaOptions = {},
  config: Record<string, unknown> = {},
  env: Record<string, string | undefined> = process.env,
): ResolvedOptions {
  if ("token" in config) throw new RangeError("put the gateway token in UNDENIA_TOKEN, not in opencode.json");
  const strictTimeoutMs =
    options.strictTimeoutMs ??
    parseSeconds(config.strictTimeout, "strictTimeout") ??
    parseSeconds(env.UNDENIA_OPENCODE_STRICT_TIMEOUT, "UNDENIA_OPENCODE_STRICT_TIMEOUT") ??
    2000;
  if (!Number.isFinite(strictTimeoutMs) || strictTimeoutMs <= 0) throw new RangeError("strictTimeoutMs must be positive");
  const agentId =
    options.agentId ?? parseString(config.agentId, "agentId") ?? parseString(env.UNDENIA_OPENCODE_AGENT, "UNDENIA_OPENCODE_AGENT") ?? "opencode";
  return {
    endpoint: options.endpoint ?? parseString(config.endpoint, "endpoint") ?? parseString(env.UNDENIA_ENDPOINT, "UNDENIA_ENDPOINT"),
    token: options.token ?? parseString(env.UNDENIA_TOKEN, "UNDENIA_TOKEN"),
    agentId: agentId.slice(0, 200),
    strict: options.strict ?? parseBool(config.strict, "strict") ?? parseBool(env.UNDENIA_OPENCODE_STRICT, "UNDENIA_OPENCODE_STRICT") ?? false,
    strictTimeoutMs,
    approvals:
      options.approvals ?? parseBool(config.approvals, "approvals") ?? parseBool(env.UNDENIA_OPENCODE_APPROVALS, "UNDENIA_OPENCODE_APPROVALS") ?? true,
    approver: options.approver ?? parseString(config.approver, "approver") ?? "local-user",
  };
}
