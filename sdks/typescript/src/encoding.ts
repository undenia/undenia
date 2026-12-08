// SPDX-License-Identifier: Apache-2.0
/**
 * Binary encodings and identifiers used by the evidence format (SPEC.md §2).
 * @module
 */
import { sha256 as nobleSha256 } from "@noble/hashes/sha2.js";

/** Raised for malformed base64url strings. */
export class EncodingError extends Error {
  override name = "EncodingError";
}

const ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
const LOOKUP = new Int16Array(128).fill(-1);
for (let i = 0; i < ALPHABET.length; i++) LOOKUP[ALPHABET.charCodeAt(i)] = i;

const encoder = new TextEncoder();

/** UTF-8 bytes of a string. Throws on lone surrogates. */
export function utf8(text: string): Uint8Array {
  assertWellFormed(text);
  return encoder.encode(text);
}

/** Throws when `text` contains a lone UTF-16 surrogate. */
export function assertWellFormed(text: string): void {
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i);
    if (c >= 0xd800 && c <= 0xdbff) {
      const next = text.charCodeAt(i + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) throw new EncodingError("string contains a lone surrogate");
      i++;
    } else if (c >= 0xdc00 && c <= 0xdfff) {
      throw new EncodingError("string contains a lone surrogate");
    }
  }
}

/** Encode bytes as base64url without padding (RFC 4648 §5). */
export function b64urlEncode(data: Uint8Array): string {
  let out = "";
  let i = 0;
  for (; i + 2 < data.length; i += 3) {
    const n = (data[i]! << 16) | (data[i + 1]! << 8) | data[i + 2]!;
    out += ALPHABET[(n >> 18) & 63]! + ALPHABET[(n >> 12) & 63]! + ALPHABET[(n >> 6) & 63]! + ALPHABET[n & 63]!;
  }
  const rest = data.length - i;
  if (rest === 1) {
    const n = data[i]! << 16;
    out += ALPHABET[(n >> 18) & 63]! + ALPHABET[(n >> 12) & 63]!;
  } else if (rest === 2) {
    const n = (data[i]! << 16) | (data[i + 1]! << 8);
    out += ALPHABET[(n >> 18) & 63]! + ALPHABET[(n >> 12) & 63]! + ALPHABET[(n >> 6) & 63]!;
  }
  return out;
}

/**
 * Decode canonical unpadded base64url. Non-canonical encodings (padding,
 * foreign characters, non-zero trailing bits) are rejected so that every byte
 * string has exactly one textual form.
 */
export function b64urlDecode(text: unknown, length?: number): Uint8Array {
  if (typeof text !== "string" || text.length % 4 === 1) {
    throw new EncodingError("not canonical unpadded base64url");
  }
  const out = new Uint8Array(Math.floor((text.length * 3) / 4));
  let bits = 0;
  let acc = 0;
  let o = 0;
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    const v = code < 128 ? LOOKUP[code]! : -1;
    if (v < 0) throw new EncodingError("not canonical unpadded base64url");
    acc = (acc << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      out[o++] = (acc >> bits) & 0xff;
    }
  }
  if (bits > 0 && (acc & ((1 << bits) - 1)) !== 0) {
    throw new EncodingError("not canonical unpadded base64url");
  }
  if (length !== undefined && out.length !== length) {
    throw new EncodingError(`expected ${length} bytes, got ${out.length}`);
  }
  return out;
}

/** SHA-256 digest (FIPS 180-4) of bytes, or of a string encoded as UTF-8. */
export function sha256(data: Uint8Array | string): Uint8Array {
  return nobleSha256(typeof data === "string" ? utf8(data) : data);
}

/** base64url SHA-256 of bytes or of a UTF-8 string. */
export function sha256B64url(data: Uint8Array | string): string {
  return b64urlEncode(sha256(data));
}

/** Constant-length byte comparison. */
export function bytesEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i]! ^ b[i]!;
  return diff === 0;
}

/** Concatenate byte arrays. */
export function concatBytes(...parts: Uint8Array[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) {
    out.set(p, o);
    o += p.length;
  }
  return out;
}

const UUID7_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/** True for a lowercase hyphenated RFC 9562 UUID version 7, variant 10. */
export function isUuidV7(value: unknown): value is string {
  return typeof value === "string" && UUID7_RE.test(value);
}

function randomBytes(n: number): Uint8Array {
  const out = new Uint8Array(n);
  globalThis.crypto.getRandomValues(out);
  return out;
}

let lastMs = 0;
let lastCounter = 0;

/**
 * Generate a lowercase hyphenated UUID v7 (RFC 9562 §5.7), strictly
 * increasing within one process (12-bit counter in `rand_a`).
 */
export function uuid7(): string {
  let now = Date.now();
  if (now <= lastMs) {
    lastCounter++;
    if (lastCounter > 0xfff) {
      lastMs++;
      lastCounter = 0;
    }
    now = lastMs;
  } else {
    lastMs = now;
    const r = randomBytes(2);
    lastCounter = ((r[0]! << 8) | r[1]!) & 0x7ff;
  }
  const b = randomBytes(16);
  const ms = BigInt(now);
  for (let i = 0; i < 6; i++) b[i] = Number((ms >> BigInt(8 * (5 - i))) & 0xffn);
  b[6] = 0x70 | ((lastCounter >> 8) & 0x0f);
  b[7] = lastCounter & 0xff;
  b[8] = 0x80 | (b[8]! & 0x3f);
  const hex = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
