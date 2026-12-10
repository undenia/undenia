// SPDX-License-Identifier: Apache-2.0
/**
 * TypeScript view of an Undenia event, Evidence Format v1 (spec/SPEC.md §3).
 * The UI only displays events; it never computes or checks hashes. Use the
 * verifier for that.
 */

/** Event kinds defined in SPEC §6. Verifiers and viewers MUST accept unknown kinds. */
export const knownEventKinds = [
  'process.exec',
  'process.exit',
  'file.open',
  'file.write',
  'file.delete',
  'file.rename',
  'net.connect',
  'llm.request',
  'llm.response',
  'mcp.call',
  'mcp.result',
  'approval.requested',
  'approval.decided',
  'sensor.started',
  'sensor.stopped',
  'sensor.key_rotated',
  'sensor.gap',
  'sensor.health',
] as const;

export type KnownEventKind = (typeof knownEventKinds)[number];

export interface EventAgent {
  id: string;
  name: string;
}

export interface UndeniaEvent {
  v: number;
  id: string;
  sensor: string;
  seq: number;
  /** RFC 3339 UTC with 9 fractional digits, e.g. `2026-12-08T16:21:00.000000000Z`. */
  time: string;
  kind: KnownEventKind | (string & {});
  agent: EventAgent;
  /** Kind-specific payload. Untrusted: always read it defensively. */
  data: Record<string, unknown>;
  /** base64url hash of the previous entry. */
  prev: string;
}

export function isKnownKind(kind: string): kind is KnownEventKind {
  return (knownEventKinds as readonly string[]).includes(kind);
}

const RFC3339 = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$/;

/**
 * Parses an event time. JavaScript dates have millisecond precision, so the
 * fraction is truncated to three digits; the original string stays the
 * reference. Returns `null` for malformed input.
 */
export function parseEventTime(value: string): Date | null {
  const m = RFC3339.exec(value);
  if (!m) return null;
  const fraction = (m[2] ?? '').padEnd(3, '0').slice(0, 3);
  const date = new Date(`${m[1]}.${fraction}${m[3]}`);
  return Number.isNaN(date.getTime()) ? null : date;
}

/**
 * Whether an event comes from a best-effort capture (SPEC §6
 * `data.completeness`): the member is present and is anything but
 * `"exhaustive"`. Such events are authentic, but the sensor may have missed
 * other activity without recording a gap.
 */
export function isBestEffortEvent(event: Pick<UndeniaEvent, 'data'>): boolean {
  const data = event.data;
  if (data === null || typeof data !== 'object' || Array.isArray(data)) return false;
  if (!Object.prototype.hasOwnProperty.call(data, 'completeness')) return false;
  return data['completeness'] !== 'exhaustive';
}

/** Number of best-effort events in a list. */
export function countBestEffort(events: readonly Pick<UndeniaEvent, 'data'>[]): number {
  return events.reduce((n, e) => n + (isBestEffortEvent(e) ? 1 : 0), 0);
}
