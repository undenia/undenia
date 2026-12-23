// SPDX-License-Identifier: Apache-2.0
/**
 * Pure part of the Undenia node: hashes, envelopes and the mapping of each
 * operation to SPEC §6 declared events. No I/O, no n8n API.
 *
 * Only SHA-256 hashes of arguments, results and approver identities are put
 * in events; the hash is the one of `@undenia/sdk`'s `contentSha256` (a
 * string as UTF-8, anything else as the RFC 8785 JCS of its JSON form with
 * non-integer numbers as strings), so that someone holding the content can
 * recompute it with any Undenia SDK. The test suite checks this against the
 * SDK. The node does not depend on the SDK at run time: n8n community nodes
 * must have no runtime dependency.
 */
import { createHash, randomBytes } from "node:crypto";

/** Name and version of this package, sent as the envelope's `sdk`. */
export const CONNECTOR_NAME = "n8n-nodes-undenia";
export const CONNECTOR_VERSION = "0.1.0";

/** Longest string copied into an event (SPEC §3: 64 KiB); short labels are cut much earlier. */
export const MAX_LABEL_BYTES = 256;

/** The four kinds this node declares. */
export type DeclaredKind = "mcp.call" | "mcp.result" | "approval.requested" | "approval.decided";

/** One declared event envelope (`POST /v1/declared`). */
export interface Envelope {
  v: 1;
  type: "declared";
  id: string;
  time: string;
  kind: DeclaredKind;
  agent: { id: string; name: string };
  data: Record<string, unknown>;
  sdk: { name: string; version: string };
}

/** Where the event comes from in n8n. */
export interface Context {
  workflowId: string;
  workflowName: string;
  executionId: string;
  node: string;
  /** Overrides the declared agent id (default: the workflow id). */
  agentId?: string | undefined;
}

// -- hashing ---------------------------------------------------------------------------------

function utf8Len(s: string): number {
  return Buffer.byteLength(s, "utf8");
}

/** base64url SHA-256 of bytes. */
export function sha256B64url(data: string | Uint8Array): string {
  return createHash("sha256").update(data).digest("base64url");
}

/** JSON form of any value: `toJSON` applied (dates, Luxon), `undefined` and functions dropped or null, as JSON does. */
export function toJsonValue(value: unknown): unknown {
  if (value === undefined) return null;
  if (typeof value === "string") return value;
  const text = JSON.stringify(value, (_key, v: unknown) => (typeof v === "bigint" ? v.toString() : v));
  // JSON.stringify gives undefined for a function or a symbol at the top level.
  return typeof text === "string" ? (JSON.parse(text) as unknown) : null;
}

function canonical(value: unknown): string {
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "string") return JSON.stringify(value.toWellFormed());
  if (typeof value === "number") {
    // As @undenia/sdk: safe integers stay numbers, other numbers become their ES string.
    return Number.isSafeInteger(value) ? String(value) : JSON.stringify(String(value));
  }
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  const obj = value as Record<string, unknown>;
  // RFC 8785: members sorted by their UTF-16 code units (the default sort of JS strings).
  const keys = Object.keys(obj).sort();
  return `{${keys.map((k) => `${JSON.stringify(k.toWellFormed())}:${canonical(obj[k])}`).join(",")}}`;
}

/** The RFC 8785 canonical JSON of a value, after {@link toJsonValue}. */
export function canonicalJson(value: unknown): string {
  return canonical(toJsonValue(value));
}

/**
 * Hash of content, as `@undenia/sdk`'s `contentSha256`: bytes as is, a string
 * as UTF-8, anything else as its canonical JSON (after `toJSON`, so that a
 * date hashes as its ISO string).
 */
export function contentSha256(value: unknown): string {
  if (value instanceof Uint8Array) return sha256B64url(value);
  // A value whose JSON form is a string (a date, a Luxon DateTime) hashes as that string.
  const json = toJsonValue(value);
  if (typeof json === "string") return sha256B64url(json.toWellFormed());
  return sha256B64url(canonical(json));
}

// -- identifiers and time ----------------------------------------------------------------------

let lastMs = 0;
let counter = 0;

/** A lowercase UUID v7 (RFC 9562), increasing within the process. */
export function uuid7(now: number = Date.now()): string {
  if (now <= lastMs) {
    counter++;
    if (counter > 0xfff) {
      lastMs++;
      counter = 0;
    }
    now = lastMs;
  } else {
    lastMs = now;
    counter = randomBytes(2).readUInt16BE(0) & 0x7ff;
  }
  const b = randomBytes(16);
  b.writeUIntBE(now, 0, 6);
  b[6] = 0x70 | ((counter >> 8) & 0x0f);
  b[7] = counter & 0xff;
  b[8] = 0x80 | (b[8]! & 0x3f);
  const hex = b.toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** `YYYY-MM-DDTHH:MM:SS.nnnnnnnnnZ` (SPEC §3). */
export function formatTime(when: Date = new Date()): string {
  const iso = when.toISOString();
  return `${iso.slice(0, 19)}.${String(when.getUTCMilliseconds() * 1_000_000).padStart(9, "0")}Z`;
}

/** Cut a label to `max` UTF-8 bytes without splitting a character. */
export function cut(value: string, max: number = MAX_LABEL_BYTES): string {
  if (utf8Len(value) <= max) return value;
  let out = "";
  for (const ch of value) {
    if (utf8Len(out) + utf8Len(ch) > max) break;
    out += ch;
  }
  return out;
}

/** A label from a node parameter: a string, trimmed and cut; anything else becomes its JSON. */
export function label(value: unknown, max: number = MAX_LABEL_BYTES): string {
  if (typeof value === "string") return cut(value.trim(), max);
  if (value === undefined || value === null) return "";
  return cut(JSON.stringify(toJsonValue(value)), max);
}

// -- mapping -----------------------------------------------------------------------------------

/** What the "Tool Call → Declare" operation sends. */
export interface ToolCallInput {
  tool: string;
  server: string;
  callId: string;
  args: unknown;
  result: unknown;
  events: "callAndResult" | "callOnly" | "resultOnly";
  isError: boolean;
  error: string;
}

/** What the "Approval → Request" and "Approval → Decide" operations send. */
export interface ApprovalInput {
  requestId: string;
  action: string;
  decision: string;
  /** Who approved: hashed, never sent. Empty when unknown. */
  approverIdentity: unknown;
  /** A role or label, sent in clear as `approver` (never a name or an email). */
  approverRole: string;
}

/** Members that tie the event to n8n: workflow, execution, node. */
function where(ctx: Context): Record<string, unknown> {
  return {
    workflow_id: label(ctx.workflowId),
    execution_id: label(ctx.executionId),
    node: label(ctx.node),
    via: { name: "n8n", version: "unknown" },
  };
}

/** Data of the events of one "Tool Call → Declare" item. */
export function toolCallEvents(input: ToolCallInput, ctx: Context): [DeclaredKind, Record<string, unknown>][] {
  const base = {
    ...where(ctx),
    server: label(input.server) || "n8n:local",
    tool: label(input.tool),
    call_id: label(input.callId) || uuid7(),
    args_sha256: contentSha256(input.args),
  };
  const out: [DeclaredKind, Record<string, unknown>][] = [];
  if (input.events !== "resultOnly") out.push(["mcp.call", { ...base }]);
  if (input.events !== "callOnly") {
    const result: Record<string, unknown> = { ...base, result_sha256: contentSha256(input.result) };
    if (input.isError) {
      result.is_error = true;
      result.error = label(input.error) || "Error";
    }
    out.push(["mcp.result", result]);
  }
  return out;
}

function approverHash(identity: unknown): Record<string, unknown> {
  if (identity === undefined || identity === null || (typeof identity === "string" && identity.trim() === "")) return {};
  // Normalised so that the same e-mail address typed twice hashes the same way.
  const value = typeof identity === "string" ? identity.trim().toLowerCase() : identity;
  return { approver_sha256: contentSha256(value) };
}

/** Data of an `approval.requested`. */
export function approvalRequestedEvent(input: ApprovalInput, ctx: Context): [DeclaredKind, Record<string, unknown>] {
  return [
    "approval.requested",
    {
      ...where(ctx),
      request_id: label(input.requestId) || label(ctx.executionId) || uuid7(),
      action: label(input.action),
      approver: label(input.approverRole),
      decision: "pending",
      ...approverHash(input.approverIdentity),
    },
  ];
}

/** Data of an `approval.decided`. */
export function approvalDecidedEvent(input: ApprovalInput, ctx: Context): [DeclaredKind, Record<string, unknown>] {
  return [
    "approval.decided",
    {
      ...where(ctx),
      request_id: label(input.requestId) || label(ctx.executionId) || uuid7(),
      action: label(input.action),
      approver: label(input.approverRole),
      decision: label(input.decision) || "approved",
      ...approverHash(input.approverIdentity),
    },
  ];
}

/** Wrap event data in a declared envelope attributed to the workflow. */
export function envelope(kind: DeclaredKind, data: Record<string, unknown>, ctx: Context, when: Date = new Date()): Envelope {
  return {
    v: 1,
    type: "declared",
    id: uuid7(when.getTime()),
    time: formatTime(when),
    kind,
    agent: { id: label(ctx.agentId) || `n8n-workflow-${label(ctx.workflowId) || "unsaved"}`, name: label(ctx.workflowName) },
    data,
    sdk: { name: CONNECTOR_NAME, version: CONNECTOR_VERSION },
  };
}

/** The request body for the gateway. */
export function batchBody(events: Envelope[]): string {
  return JSON.stringify({ events });
}

/** Names of errors are kept, never their messages (which can carry content). */
export function errorName(e: unknown): string {
  if (e instanceof Error) return cut(e.name || "Error", 64);
  return typeof e;
}
