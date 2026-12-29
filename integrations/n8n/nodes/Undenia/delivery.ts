// SPDX-License-Identifier: Apache-2.0
/**
 * Send declared events to `undenia-gateway` through n8n's HTTP helper (proxy,
 * TLS and credential handling stay n8n's). Never throws: the outcome says
 * whether the gateway recorded the events, and failures are counted.
 */
import type { IHttpRequestOptions } from "n8n-workflow";

import { batchBody, type Envelope, errorName } from "./evidence";

/** Most events per request (the gateway accepts at most 1,000). */
export const MAX_BATCH = 1000;

export interface DeliveryOptions {
  /** Gateway base URL, `https://...` (or `http://` on a private network). */
  url: string;
  ignoreSslIssues: boolean;
  timeoutMs: number;
}

export interface Outcome {
  ok: boolean;
  /** Short reason (HTTP status, error code or class), never a message or a body. */
  error?: string;
}

/** Counters for this n8n process. */
export const stats = { sent: 0, failed: 0, lastError: "" };

export type Send = (request: IHttpRequestOptions) => Promise<unknown>;

/** The `/v1/declared` URL of a gateway base URL, or null when it is not http(s). */
export function declaredUrl(base: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(base.trim());
  } catch {
    return null;
  }
  if ((parsed.protocol !== "https:" && parsed.protocol !== "http:") || !parsed.hostname) return null;
  if (parsed.username || parsed.password) return null;
  const path = parsed.pathname.replace(/\/+$/, "");
  return `${parsed.origin}${path}/v1/declared`;
}

/** A short, content-free reason for a failed request. */
export function reason(e: unknown): string {
  if (typeof e === "object" && e !== null) {
    const o = e as { httpCode?: unknown; statusCode?: unknown; status?: unknown; code?: unknown; cause?: unknown };
    for (const v of [o.httpCode, o.statusCode, o.status]) {
      if ((typeof v === "number" || typeof v === "string") && /^\d{3}$/.test(String(v))) return `HTTP ${String(v)}`;
    }
    if (typeof o.code === "string" && /^[A-Z0-9_]{2,40}$/.test(o.code)) return o.code;
    const cause = o.cause as { code?: unknown } | undefined;
    if (typeof cause?.code === "string" && /^[A-Z0-9_]{2,40}$/.test(cause.code)) return cause.code;
  }
  return errorName(e);
}

/** Send the events, in batches of at most {@link MAX_BATCH}. Resolves, never rejects. */
export async function deliver(send: Send, events: Envelope[], options: DeliveryOptions): Promise<Outcome> {
  if (events.length === 0) return { ok: true };
  const url = declaredUrl(options.url);
  if (!url) return fail(events.length, "invalid gateway URL");
  for (let start = 0; start < events.length; start += MAX_BATCH) {
    const batch = events.slice(start, start + MAX_BATCH);
    try {
      await send({
        url,
        method: "POST",
        headers: { "content-type": "application/json" },
        body: batchBody(batch),
        timeout: options.timeoutMs,
        skipSslCertificateValidation: options.ignoreSslIssues,
      });
      stats.sent += batch.length;
    } catch (e) {
      return fail(events.length - start, reason(e));
    }
  }
  return { ok: true };
}

function fail(count: number, error: string): Outcome {
  stats.failed += count;
  stats.lastError = error;
  return { ok: false, error };
}
