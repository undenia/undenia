// SPDX-License-Identifier: Apache-2.0
/**
 * Plugin configuration (`plugins.entries.undenia.config` in `openclaw.json`).
 * The JSON Schema below is the same as `configSchema` in `openclaw.plugin.json`
 * (a unit test checks it), so OpenClaw can validate the config without running
 * plugin code and the plugin validates it again at registration.
 * @module
 */

/** Resolved configuration. */
export interface ConnectorConfig {
  /** `unix://`, `pipe://` or `https://` endpoint; undefined means UNDENIA_ENDPOINT, else the local sensor. */
  endpoint: string | undefined;
  /** Gateway bearer token; undefined means UNDENIA_TOKEN. */
  token: string | undefined;
  strict: boolean;
  strictTimeoutMs: number;
  agentId: string | undefined;
  recordModelCalls: boolean;
  recordToolCalls: boolean;
  queueSize: number;
  timeoutMs: number | undefined;
}

export const DEFAULT_STRICT_TIMEOUT_MS = 2000;
/** OpenClaw blocks a tool call whose `before_tool_call` handler takes more than 15 s: stay below. */
export const MAX_STRICT_TIMEOUT_MS = 14_000;

export const CONFIG_JSON_SCHEMA = {
  type: "object",
  additionalProperties: false,
  properties: {
    endpoint: {
      type: "string",
      description: "unix://PATH, pipe://NAME or https://HOST[:PORT]. Default: UNDENIA_ENDPOINT, else the local sensor.",
    },
    token: {
      type: "string",
      description: "Gateway bearer token. Default: UNDENIA_TOKEN. Prefer the environment variable.",
    },
    strict: {
      type: "boolean",
      description: "Block a tool call when its mcp.call event is not accepted by the sensor or the gateway in time. Default: false.",
    },
    strictTimeoutMs: {
      type: "integer",
      minimum: 100,
      maximum: MAX_STRICT_TIMEOUT_MS,
      description: "How long strict mode waits for Undenia, in milliseconds. Default: 2000.",
    },
    agentId: {
      type: "string",
      minLength: 1,
      maxLength: 256,
      description: "Agent id declared for every event. Default: the OpenClaw agent id, else the session id.",
    },
    recordModelCalls: {
      type: "boolean",
      description: "Declare llm.request / llm.response. Needs conversation access. Default: true.",
    },
    recordToolCalls: {
      type: "boolean",
      description: "Declare mcp.call / mcp.result. Default: true.",
    },
    queueSize: {
      type: "integer",
      minimum: 1,
      maximum: 1_000_000,
      description: "Events kept in memory per agent before the newest ones are dropped. Default: 1000.",
    },
    timeoutMs: {
      type: "integer",
      minimum: 100,
      maximum: 60_000,
      description: "Transport timeout for one batch, in milliseconds. Default: 5000 (gateway), 2000 (sensor).",
    },
  },
} as const;

type Issue = { path: (string | number)[]; message: string };
export type ParseResult = { success: true; data: ConnectorConfig } | { success: false; error: { issues: Issue[] } };

const TRUE = new Set(["1", "true", "yes", "on"]);
const FALSE = new Set(["0", "false", "no", "off", ""]);

function envFlag(value: string | undefined): boolean | undefined {
  if (value === undefined) return undefined;
  const v = value.trim().toLowerCase();
  if (TRUE.has(v)) return true;
  if (FALSE.has(v)) return false;
  return undefined;
}

/**
 * Validate the raw plugin config and apply defaults. `env` supplies the
 * fallbacks `UNDENIA_OPENCLAW_STRICT` and `UNDENIA_OPENCLAW_AGENT_ID`;
 * `UNDENIA_ENDPOINT` / `UNDENIA_TOKEN` are read by the SDK when the matching
 * setting is absent.
 */
export function parseConfig(raw: unknown, env: Readonly<Record<string, string | undefined>> = {}): ParseResult {
  const issues: Issue[] = [];
  const input: Record<string, unknown> = {};
  if (raw !== undefined && raw !== null) {
    if (typeof raw !== "object" || Array.isArray(raw)) {
      return { success: false, error: { issues: [{ path: [], message: "expected a config object" }] } };
    }
    Object.assign(input, raw);
  }
  const props = CONFIG_JSON_SCHEMA.properties as Record<string, { type: string; minimum?: number; maximum?: number; minLength?: number; maxLength?: number }>;
  for (const [key, value] of Object.entries(input)) {
    const spec = props[key];
    if (!spec) {
      issues.push({ path: [key], message: "unknown setting" });
      continue;
    }
    if (value === undefined) continue;
    if (spec.type === "string") {
      if (typeof value !== "string") issues.push({ path: [key], message: "expected a string" });
      else if (spec.minLength !== undefined && value.length < spec.minLength) issues.push({ path: [key], message: "must not be empty" });
      else if (spec.maxLength !== undefined && value.length > spec.maxLength) issues.push({ path: [key], message: `at most ${spec.maxLength} characters` });
    } else if (spec.type === "boolean") {
      if (typeof value !== "boolean") issues.push({ path: [key], message: "expected true or false" });
    } else if (!Number.isSafeInteger(value)) {
      issues.push({ path: [key], message: "expected an integer" });
    } else if ((spec.minimum !== undefined && (value as number) < spec.minimum) || (spec.maximum !== undefined && (value as number) > spec.maximum)) {
      issues.push({ path: [key], message: `expected an integer between ${spec.minimum} and ${spec.maximum}` });
    }
  }
  const endpoint = input.endpoint as string | undefined;
  if (typeof endpoint === "string" && !/^(unix:\/\/|pipe:\/\/|https:\/\/|\\\\\.\\pipe\\)/.test(endpoint)) {
    issues.push({ path: ["endpoint"], message: "must start with unix://, pipe:// or https://" });
  }
  if (input.strict === true && input.recordToolCalls === false) {
    issues.push({ path: ["strict"], message: "strict mode needs recordToolCalls" });
  }
  if (issues.length) return { success: false, error: { issues } };
  const envAgent = env.UNDENIA_OPENCLAW_AGENT_ID?.trim();
  return {
    success: true,
    data: {
      endpoint: endpoint || undefined,
      token: (input.token as string | undefined) || undefined,
      strict: (input.strict as boolean | undefined) ?? envFlag(env.UNDENIA_OPENCLAW_STRICT) ?? false,
      strictTimeoutMs: (input.strictTimeoutMs as number | undefined) ?? DEFAULT_STRICT_TIMEOUT_MS,
      agentId: (input.agentId as string | undefined) ?? (envAgent ? envAgent.slice(0, 256) : undefined),
      recordModelCalls: (input.recordModelCalls as boolean | undefined) ?? true,
      recordToolCalls: (input.recordToolCalls as boolean | undefined) ?? true,
      queueSize: (input.queueSize as number | undefined) ?? 1000,
      timeoutMs: input.timeoutMs as number | undefined,
    },
  };
}

/** The config schema object handed to `definePluginEntry`. */
export const configSchema = {
  safeParse(value: unknown): { success: true; data: unknown } | { success: false; error: { issues: Issue[] } } {
    const parsed = parseConfig(value);
    // OpenClaw keeps the raw object; defaults are applied again at registration.
    return parsed.success ? { success: true, data: value } : parsed;
  },
  jsonSchema: CONFIG_JSON_SCHEMA as unknown as Record<string, unknown>,
};
