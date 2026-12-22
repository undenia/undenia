// SPDX-License-Identifier: Apache-2.0
/**
 * Declare application events (LLM calls, MCP tool calls, approvals) to the
 * local sensor or to the gateway.
 *
 * Guarantees:
 * - no sensitive content leaves the process in clear: prompts, bodies,
 *   arguments and results are replaced by their SHA-256 (SPEC.md §6), see
 *   {@link sanitizeData};
 * - never blocks or breaks the agent: {@link Client.emit} only enqueues; a
 *   background loop sends batches with timeouts and bounded retries; when the
 *   bounded queue is full the newest event is dropped and counted;
 * - for strict modes only, {@link Client.sendNow} sends one event at once,
 *   outside the queue, and resolves only when the sensor or the gateway
 *   accepted it (one attempt, bounded by a timeout).
 *
 * Transports are injected; Node.js transports (Unix socket, named pipe,
 * HTTPS) live in `@undenia/sdk/node`.
 * @module
 */
import { formatTime, MAX_STRING_BYTES } from "./chain.js";
import { EncodingError, sha256B64url, utf8, uuid7 } from "./encoding.js";
import { canonicalize, JcsError, type JsonObject, type JsonValue, numberToString } from "./jcs.js";
import { VERSION } from "./version.js";

export const SDK_NAME = "undenia-typescript";
/** Declared events larger than this after sanitizing are rejected. */
export const MAX_DECLARED_EVENT_BYTES = 1024 * 1024;

/** `data` members whose value is always replaced by `<name>_sha256` (case-insensitive, any depth). */
export const SENSITIVE_KEYS: ReadonlySet<string> = new Set([
  "api_key",
  "args",
  "arguments",
  "authorization",
  "body",
  "completion",
  "content",
  "contents",
  "cookie",
  "headers",
  "input",
  "messages",
  "output",
  "password",
  "prompt",
  "prompts",
  "response",
  "result",
  "secret",
  "system",
  "text",
  "token",
]);

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const proto: unknown = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function define(obj: JsonObject, key: string, value: JsonValue): void {
  Object.defineProperty(obj, key, { value, enumerable: true, writable: true, configurable: true });
}

function toJson(value: unknown, depth: number, sensitive: boolean): JsonValue {
  if (depth > 32) throw new RangeError("data is nested too deeply");
  if (value === null || typeof value === "boolean" || typeof value === "string") return value;
  if (typeof value === "number") {
    // SPEC.md §3: floats (and integers outside ±(2^53-1)) are carried as strings.
    return Number.isSafeInteger(value) ? value : numberToString(value);
  }
  if (typeof value === "bigint") {
    return value <= BigInt(Number.MAX_SAFE_INTEGER) && value >= -BigInt(Number.MAX_SAFE_INTEGER)
      ? Number(value)
      : value.toString();
  }
  if (value instanceof Uint8Array) return contentSha256(value);
  if (Array.isArray(value)) return value.map((v) => toJson(v, depth + 1, sensitive));
  if (isPlainObject(value)) {
    const out: JsonObject = {};
    for (const [key, item] of Object.entries(value)) {
      if (sensitive && (SENSITIVE_KEYS.has(key.toLowerCase()) || item instanceof Uint8Array)) {
        define(out, `${key}_sha256`, contentSha256(item));
      } else {
        define(out, key, toJson(item, depth + 1, sensitive));
      }
    }
    return out;
  }
  throw new TypeError(`cannot encode ${typeof value} in event data`);
}

/**
 * base64url SHA-256 of content: bytes as is, strings as UTF-8, anything else
 * as the JCS of its JSON form (floats as RFC 8785 number strings).
 */
export function contentSha256(value: unknown): string {
  if (value instanceof Uint8Array) return sha256B64url(value);
  if (typeof value === "string") return sha256B64url(utf8(value));
  return sha256B64url(canonicalize(toJson(value, 0, false)));
}

function truncate(value: JsonValue): [JsonValue, boolean] {
  if (typeof value === "string") {
    const bytes = utf8(value);
    if (bytes.length <= MAX_STRING_BYTES) return [value, false];
    let end = MAX_STRING_BYTES;
    while (end > 0 && (bytes[end]! & 0xc0) === 0x80) end--;
    return [new TextDecoder().decode(bytes.subarray(0, end)), true];
  }
  if (Array.isArray(value)) {
    let t = false;
    const items = value.map((v) => {
      const [nv, c] = truncate(v);
      t ||= c;
      return nv;
    });
    return [items, t];
  }
  if (value !== null && typeof value === "object") {
    let t = false;
    const out: JsonObject = {};
    for (const [k, v] of Object.entries(value)) {
      const [nv, c] = truncate(v);
      t ||= c;
      define(out, k, nv);
    }
    return [out, t];
  }
  return [value, false];
}

/**
 * Make `data` safe to send: sensitive members and binary values become
 * `<name>_sha256`; floats and out-of-range integers become strings; strings
 * longer than 64 KiB are truncated and `truncated` is set.
 */
export function sanitizeData(data: Record<string, unknown>): JsonObject {
  const [clean, truncated] = truncate(toJson(data, 0, true)) as [JsonObject, boolean];
  if (truncated) clean.truncated = true;
  return clean;
}

/** A batch could not be delivered; `retryable` tells whether to try again. */
export class TransportError extends Error {
  override name = "TransportError";
  constructor(
    message: string,
    readonly retryable: boolean,
  ) {
    super(message);
  }
}

/** Per-call options a {@link Transport} may honour. */
export interface TransportSendOptions {
  /** Aborts the delivery; a transport that honours it rejects promptly and releases its connection. */
  signal?: AbortSignal;
}

/** Delivers a batch of serialized declared events (JCS bytes, no newline). */
export interface Transport {
  /**
   * Resolve once the receiver accepted the batch; reject (preferably with a
   * {@link TransportError}) otherwise. `options` is optional for backward
   * compatibility: a transport that ignores `signal` still works, because
   * {@link Client.sendNow} bounds the wait itself.
   */
  send(batch: Uint8Array[], options?: TransportSendOptions): Promise<void>;
}

/** Default timeout of {@link Client.sendNow}, in milliseconds (like `UNDENIA_LITELLM_STRICT_TIMEOUT`). */
export const DEFAULT_SEND_NOW_TIMEOUT_MS = 2000;

/** Options of {@link Client.sendNow}. */
export interface SendNowOptions {
  /** How long to wait for the sensor or the gateway, in milliseconds. Default {@link DEFAULT_SEND_NOW_TIMEOUT_MS}. */
  timeoutMs?: number;
  /** Abort the wait early (the caller gave up). */
  signal?: AbortSignal;
}

/** Counters of a {@link Client}. */
export interface ClientStats {
  queued: number;
  sent: number;
  droppedQueueFull: number;
  droppedAfterRetries: number;
  rejected: number;
  lastError: string | null;
}

/** Options of {@link Client}. */
export interface ClientOptions {
  agentId: string;
  agentName?: string;
  transport: Transport;
  queueSize?: number;
  batchSize?: number;
  flushIntervalMs?: number;
  maxRetries?: number;
  backoffBaseMs?: number;
  backoffMaxMs?: number;
  onError?: (message: string) => void;
}

const sleep = (ms: number): Promise<void> =>
  new Promise((resolve) => {
    const t = setTimeout(resolve, ms);
    (t as { unref?: () => void }).unref?.();
  });

function randomUnit(): number {
  const b = new Uint32Array(1);
  globalThis.crypto.getRandomValues(b);
  return b[0]! / 2 ** 32;
}

/** Non-blocking emitter of declared events. */
export class Client {
  readonly agent: { id: string; name: string };
  private readonly transport: Transport;
  private readonly queue: Uint8Array[] = [];
  private readonly queueSize: number;
  private readonly batchSize: number;
  private readonly flushIntervalMs: number;
  private readonly maxRetries: number;
  private readonly backoffBaseMs: number;
  private readonly backoffMaxMs: number;
  private readonly onError: ((message: string) => void) | undefined;
  private readonly counters: ClientStats = {
    queued: 0,
    sent: 0,
    droppedQueueFull: 0,
    droppedAfterRetries: 0,
    rejected: 0,
    lastError: null,
  };
  private closed = false;
  private running: Promise<void> | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;

  constructor(options: ClientOptions) {
    if (!options.agentId) throw new RangeError("agentId must not be empty");
    this.queueSize = options.queueSize ?? 1000;
    this.batchSize = options.batchSize ?? 100;
    if (this.queueSize < 1 || this.queueSize > 1_000_000 || this.batchSize < 1 || this.batchSize > 10_000) {
      throw new RangeError("queueSize or batchSize out of range");
    }
    this.flushIntervalMs = options.flushIntervalMs ?? 500;
    this.maxRetries = options.maxRetries ?? 5;
    this.backoffBaseMs = options.backoffBaseMs ?? 200;
    this.backoffMaxMs = options.backoffMaxMs ?? 5000;
    if (this.maxRetries < 0 || this.flushIntervalMs <= 0) throw new RangeError("invalid timing parameters");
    this.agent = { id: options.agentId, name: options.agentName ?? "" };
    this.transport = options.transport;
    this.onError = options.onError;
  }

  /** A snapshot of the counters. */
  get stats(): ClientStats {
    return { ...this.counters };
  }

  /**
   * Sanitize and enqueue one declared event. Returns false if it was dropped.
   * Throws only for programming errors (unsupported value types, empty kind).
   */
  emit(kind: string, data: Record<string, unknown>): boolean {
    const encoded = this.encode(kind, data);
    if (this.closed || encoded.length > MAX_DECLARED_EVENT_BYTES) {
      this.counters.rejected++;
      return false;
    }
    if (this.queue.length >= this.queueSize) {
      this.counters.droppedQueueFull++;
      return false;
    }
    this.queue.push(encoded);
    this.counters.queued++;
    this.schedule(this.queue.length >= this.batchSize ? 0 : this.flushIntervalMs);
    return true;
  }

  /**
   * Sanitize and send one declared event at once, bypassing the queue. For
   * strict modes, where an action must not proceed without its evidence;
   * everyone else should use {@link emit}, which never waits.
   *
   * Makes exactly one attempt (no retry) and resolves only when the transport
   * accepted the event: written to the sensor's socket or pipe, or answered
   * 2xx by the gateway. Rejects with a {@link TransportError} when the event
   * is refused (client closed, event too large), when the transport fails,
   * or when it does not answer within `timeoutMs` (default 2,000 ms); the
   * transport is then aborted through its `signal`. A rejection does not
   * prove that the receiver did not record the event (it may have answered
   * too late). Rejects with a `RangeError` for programming errors
   * (unsupported value types, empty kind), like {@link emit} throws.
   *
   * Events already queued by {@link emit} are not waited for: the event may
   * reach the receiver before them.
   *
   * Counters: `sent` on success, `rejected` for a refused event,
   * `droppedAfterRetries` for a failed or late delivery (same as the Python
   * SDK's `send_now`).
   */
  async sendNow(kind: string, data: Record<string, unknown>, options: SendNowOptions = {}): Promise<void> {
    const timeoutMs = options.timeoutMs ?? DEFAULT_SEND_NOW_TIMEOUT_MS;
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new RangeError("timeoutMs must be a positive number");
    const encoded = this.encode(kind, data);
    if (this.closed) {
      this.counters.rejected++;
      throw new TransportError("sendNow: the client is closed", false);
    }
    if (encoded.length > MAX_DECLARED_EVENT_BYTES) {
      this.counters.rejected++;
      throw new TransportError("sendNow: the event is too large", false);
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let onAbort: (() => void) | undefined;
    const outer = options.signal;
    const stopped = new Promise<never>((_, reject) => {
      const fail = (message: string): void => {
        controller.abort();
        reject(new TransportError(message, true));
      };
      timer = setTimeout(() => {
        fail(`sendNow: not accepted within ${timeoutMs} ms`);
      }, timeoutMs);
      if (outer) {
        onAbort = () => {
          fail("sendNow: aborted by the caller");
        };
        if (outer.aborted) onAbort();
        else outer.addEventListener("abort", onAbort, { once: true });
      }
    });
    try {
      // Promise.race also bounds a transport that ignores the signal.
      await Promise.race([this.transport.send([encoded], { signal: controller.signal }), stopped]);
    } catch (e) {
      const err =
        e instanceof TransportError ? e : new TransportError(`sendNow: transport failed: ${e instanceof Error ? e.name : "Error"}`, true);
      this.counters.droppedAfterRetries++;
      this.recordError(err.message);
      throw err;
    } finally {
      clearTimeout(timer);
      if (outer && onAbort) outer.removeEventListener("abort", onAbort);
    }
    this.counters.sent++;
  }

  /** Sanitize and encode one envelope (shared by {@link emit} and {@link sendNow}). */
  private encode(kind: string, data: Record<string, unknown>): Uint8Array {
    if (typeof kind !== "string" || !kind) throw new RangeError("kind must be a non-empty string");
    let clean: JsonObject;
    try {
      clean = sanitizeData(data);
    } catch (e) {
      if (e instanceof EncodingError) throw new RangeError(`event data is not representable: ${e.message}`, { cause: e });
      throw e;
    }
    const envelope = {
      v: 1,
      type: "declared",
      id: uuid7(),
      time: formatTime(),
      kind,
      agent: this.agent,
      data: clean,
      sdk: { name: SDK_NAME, version: VERSION },
    };
    try {
      return canonicalize(envelope);
    } catch (e) {
      if (e instanceof JcsError) throw new RangeError(`event data is not representable: ${e.message}`, { cause: e });
      throw e;
    }
  }

  /** Wait until the queue is empty. Resolves false on timeout. */
  async flush(timeoutMs = 5000): Promise<boolean> {
    const deadline = Date.now() + timeoutMs;
    while (this.queue.length || this.running) {
      if (!this.running) this.kick();
      const remaining = deadline - Date.now();
      if (remaining <= 0) return false;
      await Promise.race([this.running ?? Promise.resolve(), sleep(Math.min(remaining, 50))]);
    }
    return true;
  }

  /** Flush, then refuse new events. Idempotent. */
  async close(timeoutMs = 5000): Promise<boolean> {
    const flushed = await this.flush(timeoutMs);
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    return flushed;
  }

  // -- SPEC.md §6 helpers --------------------------------------------------------

  /** Declare an `llm.request`; `body` is hashed, never sent. */
  llmRequest(o: { provider: string; model: string; requestId: string; body: unknown; tokensIn?: number; extra?: Record<string, unknown> }): boolean {
    return this.emit("llm.request", {
      ...o.extra,
      provider: o.provider,
      model: o.model,
      request_id: o.requestId,
      body_sha256: contentSha256(o.body),
      tokens_in: o.tokensIn ?? 0,
      tokens_out: 0,
    });
  }

  /** Declare an `llm.response`; `body` is hashed, never sent. */
  llmResponse(o: {
    provider: string;
    model: string;
    requestId: string;
    body: unknown;
    tokensIn?: number;
    tokensOut?: number;
    extra?: Record<string, unknown>;
  }): boolean {
    return this.emit("llm.response", {
      ...o.extra,
      provider: o.provider,
      model: o.model,
      request_id: o.requestId,
      body_sha256: contentSha256(o.body),
      tokens_in: o.tokensIn ?? 0,
      tokens_out: o.tokensOut ?? 0,
    });
  }

  /** Declare an `mcp.call`; `args` are hashed, never sent. */
  mcpCall(o: { server: string; tool: string; callId: string; args: unknown; extra?: Record<string, unknown> }): boolean {
    return this.emit("mcp.call", {
      ...o.extra,
      server: o.server,
      tool: o.tool,
      call_id: o.callId,
      args_sha256: contentSha256(o.args),
    });
  }

  /** Declare an `mcp.result`; `args` and `result` are hashed, never sent. */
  mcpResult(o: { server: string; tool: string; callId: string; args: unknown; result: unknown; extra?: Record<string, unknown> }): boolean {
    return this.emit("mcp.result", {
      ...o.extra,
      server: o.server,
      tool: o.tool,
      call_id: o.callId,
      args_sha256: contentSha256(o.args),
      result_sha256: contentSha256(o.result),
    });
  }

  /** Declare an `approval.requested` (decision is `"pending"`). */
  approvalRequested(o: { requestId: string; action: string; approver?: string; extra?: Record<string, unknown> }): boolean {
    return this.emit("approval.requested", {
      ...o.extra,
      request_id: o.requestId,
      action: o.action,
      approver: o.approver ?? "",
      decision: "pending",
    });
  }

  /** Declare an `approval.decided`. */
  approvalDecided(o: { requestId: string; action: string; approver: string; decision: string; extra?: Record<string, unknown> }): boolean {
    return this.emit("approval.decided", {
      ...o.extra,
      request_id: o.requestId,
      action: o.action,
      approver: o.approver,
      decision: o.decision,
    });
  }

  // -- background sender -------------------------------------------------------------

  private schedule(delayMs: number): void {
    if (this.running) return;
    if (delayMs === 0) {
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      this.kick();
      return;
    }
    if (this.timer) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.kick();
    }, delayMs);
    (this.timer as { unref?: () => void }).unref?.();
  }

  private kick(): void {
    if (this.running || !this.queue.length) return;
    this.running = this.drain().finally(() => {
      this.running = null;
      if (this.queue.length && !this.closed) this.schedule(this.flushIntervalMs);
    });
  }

  private async drain(): Promise<void> {
    while (this.queue.length) {
      const batch = this.queue.splice(0, this.batchSize);
      if (await this.deliver(batch)) this.counters.sent += batch.length;
      else this.counters.droppedAfterRetries += batch.length;
    }
  }

  private async deliver(batch: Uint8Array[]): Promise<boolean> {
    for (let attempt = 0; ; attempt++) {
      try {
        await this.transport.send(batch);
        return true;
      } catch (e) {
        const retryable = e instanceof TransportError ? e.retryable : true;
        this.recordError(e instanceof TransportError ? e.message : `transport failed: ${e instanceof Error ? e.name : "Error"}`);
        if (!retryable || attempt >= this.maxRetries) return false;
      }
      const cap = Math.min(this.backoffMaxMs, this.backoffBaseMs * 2 ** (attempt + 1));
      await sleep(this.closed ? Math.min(cap, 50) : randomUnit() * cap);
    }
  }

  private recordError(message: string): void {
    this.counters.lastError = message;
    try {
      this.onError?.(message);
    } catch {
      // an error callback must never break the client
    }
  }
}
