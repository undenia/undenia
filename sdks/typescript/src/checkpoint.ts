// SPDX-License-Identifier: Apache-2.0
/**
 * Signed checkpoints of a chain head (SPEC.md §5) and signed key rotations.
 * @module
 */
import { FORMAT_VERSION, formatTime, validateTime } from "./chain.js";
import { ed25519PublicKey, isSmallOrderEncoding, signEd25519, verifyEd25519 } from "./ed25519.js";
import { b64urlDecode, b64urlEncode, concatBytes, EncodingError, isUuidV7, utf8 } from "./encoding.js";
import { canonicalize, type JsonObject } from "./jcs.js";

export const CHECKPOINT_PREFIX = utf8("undenia/v1/checkpoint\u0000");
export const KEY_ROTATION_PREFIX = utf8("undenia/v1/key-rotation\u0000");
export const CHECKPOINT_MEMBERS = ["v", "type", "sensor", "seq", "head", "time", "key", "sig"] as const;

/** A checkpoint as defined by SPEC.md §5. */
export interface Checkpoint extends JsonObject {
  v: number;
  type: "checkpoint";
  sensor: string;
  seq: number;
  head: string;
  time: string;
  key: string;
  sig: string;
}

/** Raised when a checkpoint cannot be built. */
export class CheckpointError extends Error {
  override name = "CheckpointError";
}

/** base64url of the raw public key of a 32-byte secret key. */
export function publicKeyB64(secretKey: Uint8Array): string {
  return b64urlEncode(ed25519PublicKey(secretKey));
}

/** Bytes signed by the sensor: prefix || 0x00 || JCS(checkpoint without `sig`). */
export function checkpointMessage(checkpoint: JsonObject): Uint8Array {
  const body: JsonObject = {};
  for (const [k, v] of Object.entries(checkpoint)) if (k !== "sig") body[k] = v;
  return concatBytes(CHECKPOINT_PREFIX, canonicalize(body));
}

/** Structural problems of a checkpoint (empty when well formed). */
export function validateCheckpoint(checkpoint: unknown): string[] {
  if (typeof checkpoint !== "object" || checkpoint === null || Array.isArray(checkpoint)) {
    return ["checkpoint is not an object"];
  }
  const cp = checkpoint as Record<string, unknown>;
  const problems: string[] = [];
  const keys = Object.keys(cp);
  const missing = CHECKPOINT_MEMBERS.filter((k) => !keys.includes(k));
  const extra = keys.filter((k) => !(CHECKPOINT_MEMBERS as readonly string[]).includes(k)).sort();
  if (missing.length) problems.push(`missing members: ${[...missing].sort().join(", ")}`);
  if (extra.length) problems.push(`unexpected members: ${extra.join(", ")}`);
  if ("v" in cp && cp.v !== FORMAT_VERSION) problems.push("v must be the integer 1");
  if (cp.type !== "checkpoint") problems.push('type must be "checkpoint"');
  if ("sensor" in cp && !isUuidV7(cp.sensor)) problems.push("sensor must be a lowercase UUID v7");
  if ("seq" in cp && !(Number.isSafeInteger(cp.seq) && (cp.seq as number) >= 0)) {
    problems.push("seq must be an integer in 0 … 2^53-1");
  }
  if ("time" in cp && !validateTime(cp.time)) problems.push("time must be RFC 3339 UTC with 9 fractional digits and Z");
  for (const [name, length] of [["head", 32], ["key", 32], ["sig", 64]] as const) {
    if (name in cp) {
      try {
        b64urlDecode(cp[name], length);
      } catch (e) {
        if (!(e instanceof EncodingError)) throw e;
        problems.push(`${name} must be base64url of ${length} bytes`);
      }
    }
  }
  return problems;
}

/** Build and sign a checkpoint for the event at `seq` whose entry hash is `head`. */
export function signCheckpoint(
  secretKey: Uint8Array,
  options: { sensor: string; seq: number; head: Uint8Array; time?: string },
): Checkpoint {
  if (options.head.length !== 32) throw new CheckpointError("head must be 32 bytes");
  const cp: Checkpoint = {
    v: FORMAT_VERSION,
    type: "checkpoint",
    sensor: options.sensor,
    seq: options.seq,
    head: b64urlEncode(options.head),
    time: options.time ?? formatTime(),
    key: publicKeyB64(secretKey),
    sig: b64urlEncode(new Uint8Array(64)),
  };
  const problems = validateCheckpoint(cp);
  if (problems.length) throw new CheckpointError(problems.join("; "));
  cp.sig = b64urlEncode(signEd25519(secretKey, checkpointMessage(cp)));
  return cp;
}

/** Verify the Ed25519 signature of a structurally valid checkpoint. */
export async function verifyCheckpointSignature(checkpoint: JsonObject): Promise<boolean> {
  let key: Uint8Array;
  let sig: Uint8Array;
  let message: Uint8Array;
  try {
    key = b64urlDecode(checkpoint.key, 32);
    sig = b64urlDecode(checkpoint.sig, 64);
    message = checkpointMessage(checkpoint);
  } catch {
    return false;
  }
  return verifyEd25519(key, sig, message);
}

/** Bytes signed by the old key of a `sensor.key_rotated` event (reference implementation). */
export function keyRotationMessage(sensor: string, oldKey: string, newKey: string): Uint8Array {
  return concatBytes(KEY_ROTATION_PREFIX, canonicalize({ sensor, old_key: oldKey, new_key: newKey }));
}

/** Build the `data` of a `sensor.key_rotated` event. */
export function signKeyRotation(oldSecretKey: Uint8Array, options: { sensor: string; newKey: string }): JsonObject {
  const oldKey = publicKeyB64(oldSecretKey);
  if (oldKey === options.newKey) throw new CheckpointError("new_key must differ from old_key");
  const sig = signEd25519(oldSecretKey, keyRotationMessage(options.sensor, oldKey, options.newKey));
  return { old_key: oldKey, new_key: options.newKey, sig_by_old: b64urlEncode(sig) };
}

/** Verify `sig_by_old` of a `sensor.key_rotated` event's `data`. */
export async function verifyKeyRotation(sensor: string, data: JsonObject): Promise<boolean> {
  const { old_key: oldKey, new_key: newKey, sig_by_old: sig } = data;
  if (typeof oldKey !== "string" || typeof newKey !== "string" || typeof sig !== "string" || oldKey === newKey) {
    return false;
  }
  let oldRaw: Uint8Array;
  let newRaw: Uint8Array;
  let sigRaw: Uint8Array;
  try {
    oldRaw = b64urlDecode(oldKey, 32);
    newRaw = b64urlDecode(newKey, 32);
    sigRaw = b64urlDecode(sig, 64);
  } catch {
    return false;
  }
  if (isSmallOrderEncoding(newRaw)) return false;
  return verifyEd25519(oldRaw, sigRaw, keyRotationMessage(sensor, oldKey, newKey));
}
