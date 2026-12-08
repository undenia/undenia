// SPDX-License-Identifier: Apache-2.0
import {
  ChainWriter,
  canonicalizeString,
  type Checkpoint,
  entryHash,
  type JsonObject,
  publicKeyB64,
  signCheckpoint,
  type UndeniaEvent,
} from "../src/index.js";
import { ed25519RandomSecretKey } from "../src/ed25519.js";

export { ed25519RandomSecretKey };

export type RecordValue = UndeniaEvent | Checkpoint;

export interface Export {
  sensor: string;
  secretKey: Uint8Array;
  publicKey: string;
  records: JsonObject[];
}

export function buildExport(
  n: number,
  options: { checkpointsAt?: number[]; secretKey?: Uint8Array; kinds?: Record<number, [string, JsonObject]> } = {},
): Export {
  const secretKey = options.secretKey ?? ed25519RandomSecretKey();
  const writer = new ChainWriter();
  const records: JsonObject[] = [];
  const cps = new Set(options.checkpointsAt ?? []);
  for (let i = 0; i < n; i++) {
    const [kind, data] = options.kinds?.[i] ?? ["process.exit", { pid: 100 + i, code: 0 }];
    const event = writer.append(kind, data, {
      agentId: "agent-1",
      agentName: "test agent",
      time: `2026-12-08T16:21:${String(i % 60).padStart(2, "0")}.000000000Z`,
    });
    records.push(event);
    if (cps.has(i)) {
      records.push(
        signCheckpoint(secretKey, { sensor: writer.sensor, seq: i, head: entryHash(event), time: "2026-12-08T16:22:00.000000000Z" }),
      );
    }
  }
  return { sensor: writer.sensor, secretKey, publicKey: publicKeyB64(secretKey), records };
}

export function lines(records: JsonObject[]): string[] {
  return records.map((r) => canonicalizeString(r));
}

export function clone<T>(value: T): T {
  return structuredClone(value);
}
