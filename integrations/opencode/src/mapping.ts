// SPDX-License-Identifier: Apache-2.0
/**
 * Pure mapping from OpenCode hook and event payloads to the `data` of Undenia
 * declared events (SPEC.md §6). No I/O. Content (arguments, outputs, error
 * messages, permission titles and patterns) is reduced to SHA-256 here, so it
 * never reaches the SDK in clear; the SDK's `sanitizeData` is a second net.
 * @module
 */
import { contentSha256, formatTime } from "@undenia/sdk";

/** `server` of tools that are not MCP tools (built-in and custom tools). */
export const LOCAL_SERVER = "opencode:local";

/** Hidden OpenCode agents that run on the side of a session and are not its agent. */
export const HIDDEN_AGENTS: ReadonlySet<string> = new Set(["title", "summary", "compaction"]);

/** Who the event is about, attached to every event. */
export interface SessionContext {
  sessionId: string;
  /** OpenCode agent name (`build`, `plan`, `general`, …), when known. */
  agent: string | undefined;
  /** Parent session for subagent sessions (`task` tool). */
  parentSessionId: string | undefined;
}

/** The `via` member: which tool reported the event. Never `source`, which the sensor and gateway reserve. */
export interface Via {
  name: "opencode";
  version: string;
}

/** OpenCode replaces characters outside `[A-Za-z0-9_-]` in MCP names by `_`. */
export function sanitizeMcpName(name: string): string {
  return name.replace(/[^a-zA-Z0-9_-]/g, "_");
}

/**
 * Split an OpenCode tool name into Undenia `server` and `tool`. MCP tools are
 * named `<server>_<tool>` by OpenCode; the longest configured server name that
 * prefixes the tool name wins. Other tools are `opencode:local`.
 */
export function toolTarget(toolName: string, mcpServers: Iterable<string>): { server: string; tool: string } {
  let best: string | undefined;
  for (const raw of mcpServers) {
    const name = sanitizeMcpName(raw);
    if (name && toolName.startsWith(`${name}_`) && toolName.length > name.length + 1 && (!best || name.length > sanitizeMcpName(best).length)) {
      best = raw;
    }
  }
  if (best === undefined) return { server: LOCAL_SERVER, tool: toolName };
  return { server: best, tool: toolName.slice(sanitizeMcpName(best).length + 1) };
}

/** SPEC §3 time of a millisecond timestamp, or undefined. */
export function msToTime(ms: unknown): string | undefined {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms <= 0) return undefined;
  const date = new Date(ms);
  return Number.isNaN(date.getTime()) ? undefined : formatTime(date);
}

function identity(ctx: SessionContext, via: Via): Record<string, unknown> {
  const out: Record<string, unknown> = { session_id: ctx.sessionId, via: { name: via.name, version: via.version } };
  if (ctx.agent) out.opencode_agent = ctx.agent;
  if (ctx.parentSessionId) out.parent_session_id = ctx.parentSessionId;
  return out;
}

/** `data` of the `mcp.call` declared from `tool.execute.before`. */
export function callData(o: {
  toolName: string;
  callId: string;
  argsSha256: string;
  mcpServers: Iterable<string>;
  ctx: SessionContext;
  via: Via;
}): Record<string, unknown> {
  const { server, tool } = toolTarget(o.toolName, o.mcpServers);
  return { ...identity(o.ctx, o.via), server, tool, call_id: o.callId, args_sha256: o.argsSha256 };
}

/**
 * The value whose hash is `result_sha256`: the text the model receives
 * (`output.output`) when it is a string, else the whole hook output (MCP
 * tools return `{content: [...]}`).
 */
export function resultValue(output: unknown): unknown {
  if (output !== null && typeof output === "object" && typeof (output as { output?: unknown }).output === "string") {
    return (output as { output: string }).output;
  }
  return output ?? "";
}

/** Non-content facts copied from a tool output's `metadata`. */
export function resultFacts(output: unknown): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const meta = output !== null && typeof output === "object" ? (output as { metadata?: unknown }).metadata : undefined;
  if (meta === null || typeof meta !== "object") return out;
  const { exit, truncated } = meta as { exit?: unknown; truncated?: unknown };
  if (typeof exit === "number" && Number.isSafeInteger(exit)) out.exit_code = exit;
  if (typeof truncated === "boolean") out.output_truncated = truncated;
  return out;
}

/** `data` of the `mcp.result` declared from `tool.execute.after` or a tool part event. */
export function resultData(o: {
  toolName: string;
  callId: string;
  argsSha256: string;
  result: unknown;
  facts?: Record<string, unknown>;
  error?: boolean;
  startedAt?: string | undefined;
  endedAt?: string | undefined;
  mcpServers: Iterable<string>;
  ctx: SessionContext;
  via: Via;
}): Record<string, unknown> {
  const { server, tool } = toolTarget(o.toolName, o.mcpServers);
  const out: Record<string, unknown> = {
    ...identity(o.ctx, o.via),
    ...o.facts,
    server,
    tool,
    call_id: o.callId,
    args_sha256: o.argsSha256,
    result_sha256: contentSha256(o.result),
  };
  if (o.error) out.error = "tool_error";
  if (o.startedAt) out.started_at = o.startedAt;
  if (o.endedAt) out.ended_at = o.endedAt;
  return out;
}

/** A tool part of a `message.part.updated` event, reduced to what the connector reads. */
export interface ToolPart {
  sessionId: string;
  callId: string;
  tool: string;
  status: "completed" | "error";
  input: unknown;
  /** `output` (completed) or `error` (error) text. */
  result: unknown;
  facts: Record<string, unknown>;
  startedAt: string | undefined;
  endedAt: string | undefined;
}

function str(value: unknown): string | undefined {
  return typeof value === "string" && value ? value : undefined;
}

/** Read a finished tool part from an OpenCode bus event, or undefined. */
export function toolPartOf(event: unknown): ToolPart | undefined {
  if (event === null || typeof event !== "object") return undefined;
  const { type, properties } = event as { type?: unknown; properties?: unknown };
  if (type !== "message.part.updated" || properties === null || typeof properties !== "object") return undefined;
  const part = (properties as { part?: unknown }).part;
  if (part === null || typeof part !== "object") return undefined;
  const p = part as { type?: unknown; tool?: unknown; callID?: unknown; sessionID?: unknown; state?: unknown };
  const tool = str(p.tool);
  const callId = str(p.callID);
  const sessionId = str(p.sessionID);
  if (p.type !== "tool" || !tool || !callId || !sessionId || p.state === null || typeof p.state !== "object") return undefined;
  const state = p.state as { status?: unknown; input?: unknown; output?: unknown; error?: unknown; metadata?: unknown; time?: unknown };
  if (state.status !== "completed" && state.status !== "error") return undefined;
  const time = state.time !== null && typeof state.time === "object" ? (state.time as { start?: unknown; end?: unknown }) : {};
  return {
    sessionId,
    callId,
    tool,
    status: state.status,
    input: state.input ?? {},
    result: state.status === "completed" ? (state.output ?? "") : (state.error ?? ""),
    facts: resultFacts({ metadata: state.metadata }),
    startedAt: msToTime(time.start),
    endedAt: msToTime(time.end),
  };
}

/** A permission prompt, from the `permission.ask` hook or a `permission.asked` / `permission.updated` event. */
export interface PermissionInfo {
  id: string;
  sessionId: string;
  /** Permission type (`bash`, `edit`, `webfetch`, …). */
  permission: string;
  callId: string | undefined;
  /** Title and patterns: may quote a command or a path, so only hashed. */
  details: unknown;
}

/** Read a permission prompt from the hook input or an event's `properties`. */
export function permissionOf(value: unknown): PermissionInfo | undefined {
  if (value === null || typeof value !== "object") return undefined;
  const v = value as {
    id?: unknown;
    sessionID?: unknown;
    type?: unknown;
    permission?: unknown;
    callID?: unknown;
    tool?: unknown;
    title?: unknown;
    pattern?: unknown;
    patterns?: unknown;
    metadata?: unknown;
  };
  const id = str(v.id);
  const sessionId = str(v.sessionID);
  const permission = str(v.permission) ?? str(v.type);
  if (!id || !sessionId || !permission) return undefined;
  const tool = v.tool !== null && typeof v.tool === "object" ? (v.tool as { callID?: unknown }) : {};
  return {
    id,
    sessionId,
    permission,
    callId: str(v.callID) ?? str(tool.callID),
    details: { title: v.title ?? null, pattern: v.pattern ?? v.patterns ?? null, metadata: v.metadata ?? null },
  };
}

/** `data` of `approval.requested`. */
export function approvalRequestedData(p: PermissionInfo, ctx: SessionContext, via: Via): Record<string, unknown> {
  const out: Record<string, unknown> = {
    ...identity(ctx, via),
    request_id: p.id,
    action: `opencode.permission.${p.permission}`.slice(0, 256),
    approver: "",
    decision: "pending",
    details_sha256: contentSha256(p.details),
  };
  if (p.callId) out.call_id = p.callId;
  return out;
}

/** Map an OpenCode permission reply to an Undenia decision. */
export function decisionOf(reply: unknown): string {
  switch (reply) {
    case "once":
    case "always":
    case "allow":
      return reply === "always" ? "approved_always" : "approved";
    case "reject":
    case "deny":
      return "rejected";
    default:
      return "unknown";
  }
}

/** A permission reply from a `permission.replied` event. */
export function permissionReplyOf(event: unknown): { id: string; sessionId: string; decision: string } | undefined {
  if (event === null || typeof event !== "object") return undefined;
  const { type, properties } = event as { type?: unknown; properties?: unknown };
  if (type !== "permission.replied" || properties === null || typeof properties !== "object") return undefined;
  const p = properties as { permissionID?: unknown; requestID?: unknown; id?: unknown; sessionID?: unknown; response?: unknown; reply?: unknown };
  const id = str(p.permissionID) ?? str(p.requestID) ?? str(p.id);
  const sessionId = str(p.sessionID);
  if (!id || !sessionId) return undefined;
  return { id, sessionId, decision: decisionOf(p.response ?? p.reply) };
}

/** `data` of `approval.decided`. */
export function approvalDecidedData(o: {
  id: string;
  permission: string | undefined;
  decision: string;
  approver: string;
  callId: string | undefined;
  ctx: SessionContext;
  via: Via;
}): Record<string, unknown> {
  const out: Record<string, unknown> = {
    ...identity(o.ctx, o.via),
    request_id: o.id,
    action: `opencode.permission.${o.permission ?? "unknown"}`.slice(0, 256),
    approver: o.approver,
    decision: o.decision,
  };
  if (o.callId) out.call_id = o.callId;
  return out;
}
