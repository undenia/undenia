// SPDX-License-Identifier: Apache-2.0
/**
 * Lightweight helpers to declare LLM and MCP tool calls. No framework
 * dependency, and an Undenia failure never breaks the traced call.
 * @module
 */
import type { Client } from "./client.js";
import { uuid7 } from "./encoding.js";

function safe(fn: () => unknown): void {
  try {
    fn();
  } catch {
    // declaring must never break the agent
  }
}

function jsonish(value: unknown, depth = 0): unknown {
  if (depth > 32) return "[nested]";
  if (value === null || ["boolean", "number", "string", "bigint"].includes(typeof value) || value instanceof Uint8Array) {
    return value;
  }
  if (value === undefined) return null;
  if (Array.isArray(value)) return value.map((v) => jsonish(v, depth + 1));
  if (typeof value === "object") {
    const proto: unknown = Object.getPrototypeOf(value);
    if (proto === Object.prototype || proto === null) {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(value)) {
        Object.defineProperty(out, k, { value: jsonish(v, depth + 1), enumerable: true, writable: true, configurable: true });
      }
      return out;
    }
  }
  return Object.prototype.toString.call(value);
}

function isPromiseLike(value: unknown): value is PromiseLike<unknown> {
  return typeof (value as { then?: unknown } | null)?.then === "function";
}

/** Handle passed to the callback of {@link traceLlm}. */
export interface LlmCall {
  readonly requestId: string;
  /** Record the response body (hashed before sending) and token counts. */
  setResponse(body: unknown, tokens?: { tokensIn?: number; tokensOut?: number }): void;
}

/**
 * Declare `llm.request` before `fn` and `llm.response` after it. On error,
 * `llm.response` carries `data.error` = the error's name (never its message).
 */
export async function traceLlm<T>(
  client: Client,
  options: { provider: string; model: string; request: unknown; requestId?: string; tokensIn?: number },
  fn: (call: LlmCall) => T | Promise<T>,
): Promise<T> {
  const requestId = options.requestId ?? uuid7();
  let response: unknown = new Uint8Array(0);
  let tokensIn = options.tokensIn ?? 0;
  let tokensOut = 0;
  const call: LlmCall = {
    requestId,
    setResponse(body, tokens = {}) {
      response = body;
      tokensIn = tokens.tokensIn ?? tokensIn;
      tokensOut = tokens.tokensOut ?? 0;
    },
  };
  const base = { provider: options.provider, model: options.model, requestId };
  safe(() => client.llmRequest({ ...base, body: options.request, tokensIn }));
  try {
    const result = await fn(call);
    safe(() => client.llmResponse({ ...base, body: response, tokensIn, tokensOut }));
    return result;
  } catch (e) {
    const name = e instanceof Error ? e.name : typeof e;
    safe(() => client.llmResponse({ ...base, body: new Uint8Array(0), tokensIn, tokensOut: 0, extra: { error: name } }));
    throw e;
  }
}

/**
 * Wrap a tool function so that each call declares `mcp.call` and
 * `mcp.result`. Arguments (the single argument, or the argument list) and the
 * result are hashed; only hashes leave the process. Works for sync and async
 * functions.
 */
export function traceTool<A extends unknown[], R>(
  client: Client,
  options: { server: string; tool?: string },
  fn: (...args: A) => R,
): (...args: A) => R {
  const tool = options.tool ?? (fn.name || "anonymous");
  return function traced(this: unknown, ...args: A): R {
    const callId = uuid7();
    const argsValue = jsonish(args.length === 1 ? args[0] : args);
    const base = { server: options.server, tool, callId, args: argsValue };
    safe(() => client.mcpCall(base));
    const finish = (result: unknown, error?: unknown): void => {
      const extra = error === undefined ? undefined : { error: error instanceof Error ? error.name : typeof error };
      safe(() => client.mcpResult({ ...base, result: jsonish(result), ...(extra ? { extra } : {}) }));
    };
    let result: R;
    try {
      result = fn.apply(this, args);
    } catch (e) {
      finish(null, e);
      throw e;
    }
    if (isPromiseLike(result)) {
      return Promise.resolve(result).then(
        (value) => {
          finish(value);
          return value;
        },
        (e: unknown) => {
          finish(null, e);
          throw e;
        },
      ) as R;
    }
    finish(result);
    return result;
  };
}
