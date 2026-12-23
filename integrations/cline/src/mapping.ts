// SPDX-License-Identifier: Apache-2.0
/**
 * Pure mapping from Cline tool hook payloads to the `data` of Undenia
 * declared events (SPEC.md §6). No I/O.
 *
 * Cline sends two payload shapes on stdin:
 *
 * - **SDK** (Cline CLI 3.x and the SDK runtime): `hookName` is `tool_call` or
 *   `tool_result`, with `tool_call: {id, name, input}` or
 *   `tool_result: {id, name, input, output, error?, durationMs, ...}`, plus
 *   the legacy `preToolUse` / `postToolUse` members.
 * - **Legacy** (Cline for VS Code, Cline CLI 2.x): `hookName` is `PreToolUse`
 *   or `PostToolUse`, with `preToolUse: {toolName, parameters}` or
 *   `postToolUse: {toolName, parameters, result, success, executionTimeMs}`;
 *   parameters are a map of strings and there is no call id.
 *
 * Arguments, results and error texts are reduced to SHA-256 here, so they
 * never reach the SDK in clear (its `sanitizeData` is a second net). Paths are
 * hashed; the `userId` Cline sends (a machine id or the login name) is never
 * copied.
 * @module
 */
import { createHash } from "node:crypto";

import { contentSha256 } from "@undenia/sdk";

/** `server` of tool calls declared from hooks (SPEC §6 has no `tool.*` kind). */
export const LOCAL_SERVER = "cline:local";

/** `post`: call and result declared together after the tool ran. `pre-and-post`: the call is declared before it runs. */
export const MODES = ["post", "pre-and-post"] as const;
export type Mode = (typeof MODES)[number];

/** A declared event, before the SDK builds the envelope. */
export interface DeclaredEvent {
  kind: "mcp.call" | "mcp.result";
  data: Record<string, unknown>;
}

/** Calls declared by a `pre` hook and waiting for their result (legacy payloads have no call id). */
export interface PendingCalls {
  /** Remember the id of a call declared before it ran. */
  put(key: string, callId: string): void;
  /** The oldest id remembered for this key, removed; undefined when none. */
  take(key: string): string | undefined;
}

export interface MapOptions {
  mode: Mode;
  /** Cline version detected at install time, used when the payload has none. */
  clineVersion?: string | undefined;
  /** MCP servers routed through `undenia-gateway`: their calls are already observed, so not declared again. */
  skipServers?: readonly string[];
  /** Unique per hook run (derived call ids of legacy payloads). */
  unique: string;
  pending?: PendingCalls | undefined;
}

export type Phase = "pre" | "post";

const PRE_HOOKS = new Set(["tool_call", "PreToolUse"]);
const POST_HOOKS = new Set(["tool_result", "PostToolUse"]);
/** Legacy tools whose parameters name an MCP server. */
const LEGACY_MCP_TOOLS = new Set(["use_mcp_tool", "access_mcp_resource"]);

type Obj = Record<string, unknown>;

function isObj(value: unknown): value is Obj {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function str(value: unknown, max = 256): string | undefined {
  return typeof value === "string" && value.length > 0 ? value.slice(0, max) : undefined;
}

function int(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}

/** `pre`, `post`, or undefined for a hook this connector does not handle. */
export function phaseOf(payload: Obj): Phase | undefined {
  const name = payload.hookName;
  if (typeof name !== "string") return undefined;
  if (PRE_HOOKS.has(name)) return "pre";
  if (POST_HOOKS.has(name)) return "post";
  return undefined;
}

/** True for payloads of the SDK runtime (Cline CLI 3.x). */
export function isSdkPayload(payload: Obj): boolean {
  return isObj(payload.tool_call) || isObj(payload.tool_result);
}

/**
 * base64url SHA-256 of a value (RFC 8785 JSON; strings as UTF-8). A value the
 * SDK refuses (nested deeper than it accepts, an unsupported type) is hashed
 * as JSON with sorted keys, and flagged.
 */
export function hashValue(value: unknown): { sha256: string; fallback: boolean } {
  try {
    return { sha256: contentSha256(value === undefined ? "" : value), fallback: false };
  } catch {
    const text = sortedJson(value);
    return { sha256: createHash("sha256").update(text, "utf8").digest("base64url"), fallback: true };
  }
}

function sortedJson(value: unknown): string {
  const seen = new WeakSet();
  const walk = (v: unknown): unknown => {
    if (v === null || typeof v !== "object") return typeof v === "bigint" ? v.toString() : v;
    if (seen.has(v)) return "[cycle]";
    seen.add(v);
    if (Array.isArray(v)) return v.map(walk);
    const out: Obj = {};
    for (const key of Object.keys(v).sort()) out[key] = walk((v as Obj)[key]);
    return out;
  };
  // JSON.stringify gives undefined for a lone undefined or function.
  const text = JSON.stringify(walk(value)) as string | undefined;
  return text ?? "";
}

/** What the mapping reads from one payload. */
export interface ToolFacts {
  phase: Phase;
  format: "sdk" | "legacy";
  hook: string;
  toolName: string;
  callId: string | undefined;
  args: unknown;
  argsForm: "input" | "parameters";
  /** Only for `post`. */
  result?: unknown;
  resultForm?: "output" | "text";
  resultMissing?: boolean;
  errorText?: string | undefined;
  success?: boolean | undefined;
  durationMs?: number | undefined;
  taskId: string | undefined;
  clineAgentId: string | undefined;
  parentAgentId: string | undefined;
  rootSessionId: string | undefined;
  iteration: number | undefined;
  workspaceRoot: string | undefined;
  clineVersion: string | undefined;
  modelProvider: string | undefined;
  model: string | undefined;
  /** Legacy `use_mcp_tool`: the server and tool it names. */
  mcpServer: string | undefined;
  mcpTool: string | undefined;
}

/** Read the facts of a tool hook payload; undefined when it is not one. */
export function toolFacts(payload: unknown): ToolFacts | undefined {
  if (!isObj(payload)) return undefined;
  const phase = phaseOf(payload);
  if (!phase) return undefined;
  const sdk = isSdkPayload(payload);
  const legacyData = phase === "pre" ? payload.preToolUse : payload.postToolUse;
  const legacy = isObj(legacyData) ? legacyData : undefined;
  const record = phase === "pre" ? payload.tool_call : payload.tool_result;
  const sdkRecord = isObj(record) ? record : undefined;
  const toolName = str(sdkRecord?.name) ?? str(legacy?.toolName);
  if (!toolName) return undefined;
  const params = isObj(legacy?.parameters) ? legacy.parameters : undefined;

  const facts: ToolFacts = {
    phase,
    format: sdk ? "sdk" : "legacy",
    hook: String(payload.hookName),
    toolName,
    callId: str(sdkRecord?.id),
    args: sdkRecord && "input" in sdkRecord ? sdkRecord.input : (params ?? {}),
    argsForm: sdkRecord && "input" in sdkRecord ? "input" : "parameters",
    taskId: str(payload.taskId),
    clineAgentId: str(payload.agent_id),
    parentAgentId: str(payload.parent_agent_id),
    rootSessionId: isObj(payload.sessionContext) ? str(payload.sessionContext.rootSessionId) : undefined,
    iteration: int(payload.iteration),
    workspaceRoot: Array.isArray(payload.workspaceRoots) ? str(payload.workspaceRoots[0], 4096) : undefined,
    clineVersion: str(payload.clineVersion, 64),
    modelProvider: isObj(payload.model) ? str(payload.model.provider, 64) : undefined,
    model: isObj(payload.model) ? str(payload.model.slug, 128) : undefined,
    mcpServer: undefined,
    mcpTool: undefined,
  };
  if (LEGACY_MCP_TOOLS.has(toolName) && params) {
    facts.mcpServer = str(params.server_name);
    facts.mcpTool = str(params.tool_name);
  } else if (toolName.includes("__")) {
    // SDK runtime: MCP tools are named `<server>__<tool>`.
    const at = toolName.indexOf("__");
    if (at > 0 && at < toolName.length - 2) {
      facts.mcpServer = toolName.slice(0, at);
      facts.mcpTool = toolName.slice(at + 2);
    }
  }
  if (phase === "post") {
    if (sdkRecord) {
      facts.resultForm = "output";
      facts.resultMissing = !("output" in sdkRecord);
      facts.result = sdkRecord.output ?? "";
      facts.errorText = typeof sdkRecord.error === "string" ? sdkRecord.error : undefined;
      facts.durationMs = int(sdkRecord.durationMs) ?? int(legacy?.executionTimeMs);
      facts.success = facts.errorText === undefined;
    } else {
      facts.resultForm = "text";
      facts.resultMissing = typeof legacy?.result !== "string";
      facts.result = typeof legacy?.result === "string" ? legacy.result : "";
      facts.success = typeof legacy?.success === "boolean" ? legacy.success : undefined;
      facts.durationMs = int(legacy?.executionTimeMs) ?? (typeof legacy?.executionTimeMs === "string" ? int(Number(legacy.executionTimeMs)) : undefined);
    }
  }
  return facts;
}

const SDK_EXIT = /exited with code (\d{1,3})\b/;
/** Cline's fixed wording for a tool that failed (legacy core `formatResponse.toolError`). */
export const LEGACY_TOOL_ERROR = "The tool execution failed with the following error:";
const LEGACY_EXIT = /^Command (?:failed with |executed successfully \()exit code (\d{1,3})\b/;

/**
 * Status facts that are not content: failed items of a multi-item tool
 * (`run_commands`, `read_files`, `editor` report `success: false` per item),
 * and the exit code of a single shell command. Read from the result, which is
 * otherwise only hashed.
 */
export function outcomeFacts(facts: ToolFacts): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (facts.phase !== "post") return out;
  if (facts.format === "sdk") {
    const items = Array.isArray(facts.result) ? facts.result : isObj(facts.result) ? [facts.result] : [];
    const objects = items.filter(isObj);
    const failed = objects.filter((i) => i.success === false);
    if (failed.length > 0) {
      out.failed_items = failed.length;
      out.items = objects.length;
    }
    if (facts.toolName === "run_commands" && objects.length === 1) {
      const only = objects[0]!;
      const match = typeof only.error === "string" ? SDK_EXIT.exec(only.error) : null;
      if (match) out.exit_code = Number(match[1]);
      else if (only.success === true) out.exit_code = 0;
    }
  } else if (facts.toolName === "execute_command" && typeof facts.result === "string") {
    const match = LEGACY_EXIT.exec(facts.result);
    if (match) out.exit_code = Number(match[1]);
  }
  return out;
}

/** True when the call goes to an MCP server routed through the gateway (already observed). */
export function isRouted(facts: ToolFacts, skipServers: readonly string[] | undefined): boolean {
  return facts.mcpServer !== undefined && (skipServers ?? []).includes(facts.mcpServer);
}

function shortHash(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("base64url").slice(0, 22);
}

/** Key pairing a legacy `pre` with its `post`: task, tool and arguments. */
export function pendingKey(facts: ToolFacts, argsSha256: string): string {
  return shortHash(`${facts.taskId ?? ""}\u0000${facts.toolName}\u0000${argsSha256}`);
}

function identity(facts: ToolFacts, version: string): Record<string, unknown> {
  const out: Record<string, unknown> = { via: { name: "cline", version }, cline_hook: facts.hook };
  if (facts.taskId) out.task_id = facts.taskId;
  if (facts.clineAgentId) out.cline_agent_id = facts.clineAgentId;
  if (facts.parentAgentId) out.parent_agent_id = facts.parentAgentId;
  if (facts.rootSessionId) out.root_session_id = facts.rootSessionId;
  if (facts.iteration !== undefined) out.iteration = facts.iteration;
  if (facts.workspaceRoot) out.workspace_sha256 = contentSha256(facts.workspaceRoot);
  if (facts.modelProvider && facts.modelProvider !== "unknown") out.model_provider = facts.modelProvider;
  if (facts.model && facts.model !== "unknown") out.model = facts.model;
  return out;
}

/** The Cline version for `via`: the payload's, else the one detected at install, else `unknown`. */
export function versionOf(facts: ToolFacts, installed: string | undefined): string {
  return facts.clineVersion ?? installed ?? "unknown";
}

/**
 * The events to declare for one hook payload (possibly none).
 *
 * - `post` mode: nothing for `pre`; `mcp.call` + `mcp.result` for `post`.
 * - `pre-and-post` mode: `mcp.call` (`declared_before_call: true`) for `pre`;
 *   `mcp.result` for `post`.
 */
export function buildEvents(payload: unknown, options: MapOptions): DeclaredEvent[] {
  const facts = toolFacts(payload);
  if (!facts || isRouted(facts, options.skipServers)) return [];
  if (facts.phase === "pre" && options.mode === "post") return [];
  const version = versionOf(facts, options.clineVersion);
  const base = identity(facts, version);
  const args = hashValue(facts.args);
  const target: Record<string, unknown> = { server: LOCAL_SERVER, tool: facts.toolName };
  if (facts.mcpServer) target.mcp_server = facts.mcpServer;
  if (facts.mcpTool) target.mcp_tool = facts.mcpTool;
  const argsPart: Record<string, unknown> = { args_sha256: args.sha256, args_form: facts.argsForm };
  if (args.fallback) argsPart.args_hash = "json-sorted";

  let callId = facts.callId;
  let derived = false;
  const key = pendingKey(facts, args.sha256);
  if (callId === undefined) {
    derived = true;
    if (facts.phase === "post" && options.mode === "pre-and-post") callId = options.pending?.take(key);
    callId ??= `cline-${shortHash(`${key}\u0000${options.unique}`)}`;
  }
  const idPart: Record<string, unknown> = { call_id: callId };
  if (derived) idPart.call_id_derived = true;

  const call: DeclaredEvent = { kind: "mcp.call", data: { ...base, ...target, ...idPart, ...argsPart } };
  if (facts.phase === "pre") {
    call.data.declared_before_call = true;
    if (derived) options.pending?.put(key, callId);
    return [call];
  }

  const result = hashValue(facts.result);
  const data: Record<string, unknown> = {
    ...base,
    ...target,
    ...idPart,
    ...argsPart,
    result_sha256: result.sha256,
    result_form: facts.resultForm,
  };
  if (result.fallback) data.result_hash = "json-sorted";
  if (facts.resultMissing) data.result_missing = true;
  if (facts.durationMs !== undefined) data.duration_ms = facts.durationMs;
  const extra = outcomeFacts(facts);
  Object.assign(data, extra);
  if (facts.errorText !== undefined) {
    data.status = "error";
    data.error = "tool_error";
    data.error_sha256 = contentSha256(facts.errorText);
  } else if (facts.success === false || (facts.format === "legacy" && typeof facts.result === "string" && facts.result.startsWith(LEGACY_TOOL_ERROR))) {
    data.status = "error";
    data.error = "tool_error";
  } else if (extra.failed_items !== undefined) {
    data.status = "error";
    data.error = "item_failed";
  } else if (typeof extra.exit_code === "number" && extra.exit_code !== 0) {
    data.status = "error";
    data.error = "command_failed";
  } else {
    data.status = "ok";
  }
  const out: DeclaredEvent[] = [];
  if (options.mode === "post") out.push(call);
  out.push({ kind: "mcp.result", data });
  return out;
}
