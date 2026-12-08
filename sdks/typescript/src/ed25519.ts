// SPDX-License-Identifier: Apache-2.0
/**
 * Ed25519 (RFC 8032) verification and signing.
 *
 * Verification uses WebCrypto when the runtime supports Ed25519 (Node.js,
 * current browsers) and falls back to the audited `@noble/ed25519`
 * otherwise. Small-order public keys and small-order `R` values are rejected
 * up front, like `ed25519-dalek`'s `verify_strict` used by the reference
 * implementation.
 * @module
 */
import * as ed from "@noble/ed25519";
import { sha512 } from "@noble/hashes/sha2.js";

ed.hashes.sha512 = sha512;

const P = (1n << 255n) - 19n;

function leToBigint(bytes: Uint8Array): bigint {
  let n = 0n;
  for (let i = bytes.length - 1; i >= 0; i--) n = (n << 8n) | BigInt(bytes[i]!);
  return n;
}

function hexLe(hex: string): bigint {
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(hex.slice(2 * i, 2 * i + 2), 16);
  return leToBigint(bytes);
}

// y-coordinates (mod p) of the eight small-order points of edwards25519.
const SMALL_ORDER_Y = new Set<bigint>([
  0n,
  1n,
  P - 1n,
  hexLe("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"),
  hexLe("c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"),
]);

/** True when a 32-byte point encoding decodes to a small-order point (any sign, canonical or not). */
export function isSmallOrderEncoding(point: Uint8Array): boolean {
  if (point.length !== 32) return false;
  const y = leToBigint(point) & ((1n << 255n) - 1n);
  return SMALL_ORDER_Y.has(y % P);
}

type Subtle = SubtleCrypto;
let webcrypto: Subtle | null | undefined;

async function subtleWithEd25519(): Promise<Subtle | null> {
  if (webcrypto !== undefined) return webcrypto;
  // `crypto` and `crypto.subtle` are missing in some runtimes (insecure browser contexts).
  const holder = globalThis as { crypto?: { subtle?: SubtleCrypto } };
  const subtle = holder.crypto?.subtle;
  if (!subtle) return (webcrypto = null);
  try {
    // Probe with a valid key (the base point encoding of a fixed key).
    const probe = ed.getPublicKey(new Uint8Array(32).fill(7));
    await subtle.importKey("raw", probe, { name: "Ed25519" }, false, ["verify"]);
    webcrypto = subtle;
  } catch {
    webcrypto = null;
  }
  return webcrypto;
}

/** Which implementation verifies signatures in this runtime. */
export async function ed25519Backend(): Promise<"webcrypto" | "noble"> {
  return (await subtleWithEd25519()) ? "webcrypto" : "noble";
}

/** Force a backend (tests). `undefined` restores auto-detection. */
export function setEd25519Backend(backend: "webcrypto" | "noble" | undefined): void {
  webcrypto = backend === "noble" ? null : undefined;
}

/** Verify an Ed25519 signature (strict: small-order key or R rejected). */
export async function verifyEd25519(publicKey: Uint8Array, signature: Uint8Array, message: Uint8Array): Promise<boolean> {
  if (publicKey.length !== 32 || signature.length !== 64) return false;
  if (isSmallOrderEncoding(publicKey) || isSmallOrderEncoding(signature.subarray(0, 32))) return false;
  const subtle = await subtleWithEd25519();
  if (subtle) {
    try {
      const key = await subtle.importKey("raw", Uint8Array.from(publicKey), { name: "Ed25519" }, false, ["verify"]);
      return await subtle.verify({ name: "Ed25519" }, key, Uint8Array.from(signature), Uint8Array.from(message));
    } catch {
      return false; // invalid point encoding
    }
  }
  try {
    return ed.verify(signature, message, publicKey, { zip215: false });
  } catch {
    return false;
  }
}

/** Sign with a 32-byte Ed25519 secret key (seed). */
export function signEd25519(secretKey: Uint8Array, message: Uint8Array): Uint8Array {
  return ed.sign(message, secretKey);
}

/** Public key of a 32-byte secret key. */
export function ed25519PublicKey(secretKey: Uint8Array): Uint8Array {
  return ed.getPublicKey(secretKey);
}

/** Fresh random 32-byte secret key. */
export function ed25519RandomSecretKey(): Uint8Array {
  return ed.utils.randomSecretKey();
}
