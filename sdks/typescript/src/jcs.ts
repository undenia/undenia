// SPDX-License-Identifier: Apache-2.0
/**
 * JSON Canonicalization Scheme (RFC 8785) restricted to the Undenia number
 * model (SPEC.md §3): numbers are integers within ±(2^53 − 1), floats are
 * carried as strings. Anything else is rejected instead of being normalised.
 *
 * {@link parse} is the matching strict parser for untrusted input. Unlike
 * `JSON.parse` it rejects duplicate keys, non-integer number tokens, `-0`,
 * lone surrogates and excessive nesting.
 * @module
 */
import { assertWellFormed, EncodingError, utf8 } from "./encoding.js";

/** A JSON value in the Undenia model. */
export type JsonValue = null | boolean | number | string | JsonValue[] | JsonObject;
/** A JSON object. */
export interface JsonObject {
  [key: string]: JsonValue;
}

/** Largest integer magnitude allowed by SPEC.md §3. */
export const MAX_SAFE_INTEGER = Number.MAX_SAFE_INTEGER;
/** Maximum nesting depth of arrays and objects. */
export const MAX_DEPTH = 64;

/** Raised when a value cannot be canonicalized or parsed under the Undenia rules. */
export class JcsError extends Error {
  override name = "JcsError";
}

function checkString(value: string): void {
  try {
    assertWellFormed(value);
  } catch (e) {
    if (e instanceof EncodingError) throw new JcsError(e.message);
    throw e;
  }
}

function isPlainObject(value: object): value is Record<string, unknown> {
  const proto: unknown = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function serialize(value: unknown, out: string[], depth: number, floats: boolean): void {
  if (value === null) {
    out.push("null");
  } else if (value === true) {
    out.push("true");
  } else if (value === false) {
    out.push("false");
  } else if (typeof value === "number") {
    if (floats && Number.isFinite(value)) {
      out.push(String(value)); // ECMAScript Number::toString is the RFC 8785 form
      return;
    }
    if (!Number.isSafeInteger(value)) {
      throw new JcsError(
        Number.isInteger(value)
          ? "integer outside ±(2^53-1)"
          : "floating-point numbers are not allowed; encode them as strings",
      );
    }
    out.push(String(value)); // String(-0) === "0"
  } else if (typeof value === "bigint") {
    if (value > BigInt(MAX_SAFE_INTEGER) || value < -BigInt(MAX_SAFE_INTEGER)) {
      throw new JcsError("integer outside ±(2^53-1)");
    }
    out.push(value.toString());
  } else if (typeof value === "string") {
    checkString(value);
    // ES2019+ JSON.stringify of a well-formed string is exactly the RFC 8785 form.
    out.push(JSON.stringify(value));
  } else if (Array.isArray(value)) {
    if (depth >= MAX_DEPTH) throw new JcsError("maximum nesting depth exceeded");
    out.push("[");
    value.forEach((item, i) => {
      if (i) out.push(",");
      serialize(item, out, depth + 1, floats);
    });
    out.push("]");
  } else if (typeof value === "object" && isPlainObject(value)) {
    if (depth >= MAX_DEPTH) throw new JcsError("maximum nesting depth exceeded");
    // Default sort compares UTF-16 code units, as RFC 8785 §3.2.3 requires.
    const keys = Object.keys(value).sort();
    out.push("{");
    keys.forEach((key, i) => {
      checkString(key);
      if (i) out.push(",");
      out.push(JSON.stringify(key), ":");
      serialize(value[key], out, depth + 1, floats);
    });
    out.push("}");
  } else {
    throw new JcsError(`value of type ${typeof value} is not JSON`);
  }
}

/** Options of {@link canonicalize}. */
export interface CanonicalizeOptions {
  /**
   * Accept non-integer numbers (full RFC 8785). Evidence (events,
   * checkpoints) never needs it and must not use it.
   */
  allowFloats?: boolean;
}

/** RFC 8785 canonical form of `value` as a string. */
export function canonicalizeString(value: unknown, options: CanonicalizeOptions = {}): string {
  const out: string[] = [];
  serialize(value, out, 0, options.allowFloats ?? false);
  return out.join("");
}

/** RFC 8785 canonical form of `value` as UTF-8 bytes. */
export function canonicalize(value: unknown, options: CanonicalizeOptions = {}): Uint8Array {
  return utf8(canonicalizeString(value, options));
}

/**
 * ECMAScript `Number.prototype.toString` of a double (RFC 8785 §3.2.2.3).
 * Floats must be carried as strings (SPEC.md §3); every SDK writes them this way.
 */
export function numberToString(value: number): string {
  return String(value);
}

// --- strict parser --------------------------------------------------------------------

const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

class Parser {
  private i = 0;
  constructor(private readonly s: string) {}

  fail(message: string): never {
    throw new JcsError(`invalid JSON at offset ${this.i}: ${message}`);
  }

  ws(): void {
    for (;;) {
      const c = this.s.charCodeAt(this.i);
      if (c === 0x20 || c === 0x09 || c === 0x0a || c === 0x0d) this.i++;
      else return;
    }
  }

  value(depth: number): JsonValue {
    this.ws();
    const c = this.s[this.i];
    switch (c) {
      case "{":
        return this.object(depth);
      case "[":
        return this.array(depth);
      case '"':
        return this.string();
      case "t":
        return this.literal("true", true);
      case "f":
        return this.literal("false", false);
      case "n":
        return this.literal("null", null);
      default:
        if (c === "-" || (c !== undefined && c >= "0" && c <= "9")) return this.number();
        return this.fail("unexpected character");
    }
  }

  literal<T extends JsonValue>(word: string, result: T): T {
    if (this.s.startsWith(word, this.i)) {
      this.i += word.length;
      return result;
    }
    return this.fail("invalid literal");
  }

  number(): number {
    const m = /^-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?/.exec(this.s.slice(this.i, this.i + 400));
    if (!m) return this.fail("invalid number");
    const token = m[0];
    if (m[1] !== undefined || m[2] !== undefined) throw new JcsError(`non-integer number ${token.slice(0, 32)} is not allowed`);
    if (token === "-0") throw new JcsError("-0 is not allowed");
    if (token.length > 17) throw new JcsError("integer outside ±(2^53-1)");
    const n = Number(token);
    if (!Number.isSafeInteger(n)) throw new JcsError("integer outside ±(2^53-1)");
    this.i += token.length;
    return n;
  }

  string(): string {
    this.i++; // opening quote
    let out = "";
    let start = this.i;
    for (;;) {
      const c = this.s.charCodeAt(this.i);
      if (Number.isNaN(c)) return this.fail("unterminated string");
      if (c === 0x22) {
        out += this.s.slice(start, this.i);
        this.i++;
        checkString(out);
        return out;
      }
      if (c < 0x20) return this.fail("control character in string");
      if (c === 0x5c) {
        out += this.s.slice(start, this.i);
        const e = this.s[this.i + 1];
        this.i += 2;
        switch (e) {
          case '"':
            out += '"';
            break;
          case "\\":
            out += "\\";
            break;
          case "/":
            out += "/";
            break;
          case "b":
            out += "\b";
            break;
          case "f":
            out += "\f";
            break;
          case "n":
            out += "\n";
            break;
          case "r":
            out += "\r";
            break;
          case "t":
            out += "\t";
            break;
          case "u": {
            const hex = this.s.slice(this.i, this.i + 4);
            if (!/^[0-9a-fA-F]{4}$/.test(hex)) return this.fail("invalid \\u escape");
            out += String.fromCharCode(parseInt(hex, 16));
            this.i += 4;
            break;
          }
          default:
            return this.fail("invalid escape");
        }
        start = this.i;
        continue;
      }
      this.i++;
    }
  }

  array(depth: number): JsonValue[] {
    if (depth >= MAX_DEPTH) throw new JcsError("maximum nesting depth exceeded");
    this.i++;
    const out: JsonValue[] = [];
    this.ws();
    if (this.s[this.i] === "]") {
      this.i++;
      return out;
    }
    for (;;) {
      out.push(this.value(depth + 1));
      this.ws();
      const c = this.s[this.i++];
      if (c === "]") return out;
      if (c !== ",") return this.fail("expected , or ]");
    }
  }

  object(depth: number): JsonObject {
    if (depth >= MAX_DEPTH) throw new JcsError("maximum nesting depth exceeded");
    this.i++;
    const out: JsonObject = {};
    this.ws();
    if (this.s[this.i] === "}") {
      this.i++;
      return out;
    }
    for (;;) {
      this.ws();
      if (this.s[this.i] !== '"') return this.fail("expected a string key");
      const key = this.string();
      if (Object.prototype.hasOwnProperty.call(out, key)) throw new JcsError("duplicate object key");
      this.ws();
      if (this.s[this.i++] !== ":") return this.fail("expected :");
      const value = this.value(depth + 1);
      // defineProperty so that a "__proto__" key stays an own data member.
      Object.defineProperty(out, key, { value, enumerable: true, writable: true, configurable: true });
      this.ws();
      const c = this.s[this.i++];
      if (c === "}") return out;
      if (c !== ",") return this.fail("expected , or }");
    }
  }

  document(): JsonValue {
    if (this.s.charCodeAt(0) === 0xfeff) throw new JcsError("byte order mark is not allowed");
    const v = this.value(0);
    this.ws();
    if (this.i !== this.s.length) this.fail("trailing characters");
    return v;
  }
}

/** Strictly parse one JSON text (string or UTF-8 bytes) from untrusted input. */
export function parse(text: string | Uint8Array): JsonValue {
  let s: string;
  if (typeof text === "string") {
    s = text;
  } else {
    try {
      s = decoder.decode(text);
    } catch {
      throw new JcsError("input is not valid UTF-8");
    }
  }
  return new Parser(s).document();
}
