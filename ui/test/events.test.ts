// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import { clip, describeEvent, num, text } from '../src/events/describe';
import { isKnownKind, knownEventKinds, parseEventTime } from '../src/events/types';
import { uiMessages } from '../src/i18n';
import { event } from './fixtures';

describe('parseEventTime', () => {
  it('parses nanosecond RFC 3339 timestamps', () => {
    expect(parseEventTime('2026-12-08T16:21:00.123456789Z')?.toISOString()).toBe('2026-12-08T16:21:00.123Z');
    expect(parseEventTime('2026-12-08T16:21:00Z')?.toISOString()).toBe('2026-12-08T16:21:00.000Z');
  });
  it('rejects malformed values', () => {
    expect(parseEventTime('yesterday')).toBeNull();
    expect(parseEventTime('2026-13-45T99:99:99Z')).toBeNull();
    expect(parseEventTime('')).toBeNull();
  });
});

describe('describeEvent', () => {
  it('has a translated label for every kind of SPEC §6', () => {
    for (const kind of knownEventKinds) {
      const d = describeEvent(event(kind, {}));
      expect(d.kindLabel).not.toBe('ui.timeline.kind.unknown');
      expect(uiMessages.en[d.kindLabel]).toBeTruthy();
    }
  });

  it('accepts unknown kinds, including prototype property names', () => {
    for (const kind of ['vendor.custom', 'constructor', '__proto__', 'toString']) {
      const d = describeEvent(event(kind, {}));
      expect(d.kindLabel).toBe('ui.timeline.kind.unknown');
      expect(d.kindValues).toEqual({ kind });
      expect(isKnownKind(kind)).toBe(false);
    }
  });

  it('quotes command arguments for display', () => {
    const d = describeEvent(event('process.exec', { path: '/bin/sh', argv: ['sh', '-c', "echo 'hi'"] }));
    expect(d.summary).toEqual({ raw: `sh -c 'echo '\\''hi'\\'''` });
  });

  it('falls back to the path when argv is missing', () => {
    expect(describeEvent(event('process.exec', { path: '/bin/ls' })).summary).toEqual({ raw: '/bin/ls' });
  });

  it('brackets IPv6 destinations', () => {
    const d = describeEvent(event('net.connect', { proto: 'tcp', dst_ip: '2001:db8::1', dst_port: 443 }));
    expect(d.summary).toEqual({ raw: '[2001:db8::1]:443 (tcp)' });
  });

  it('marks failures and losses with a tone', () => {
    expect(describeEvent(event('process.exit', { pid: 1, code: 2 })).tone).toBe('warning');
    expect(describeEvent(event('process.exit', { pid: 1, code: 0 })).tone).toBe('neutral');
    expect(describeEvent(event('sensor.gap', { from_seq: 1, to_seq: 2, reason: 'crash' })).tone).toBe('warning');
    expect(describeEvent(event('approval.decided', { decision: 'denied' })).tone).toBe('danger');
    expect(describeEvent(event('approval.decided', { decision: 'approved' })).tone).toBe('success');
  });

  it('converts cpu_pct_x100 to a ratio', () => {
    const d = describeEvent(event('sensor.health', { cpu_pct_x100: 2500, rss_bytes: 1, send_lag_ms: 2 }));
    expect(d.summary).toMatchObject({ values: { cpu: 0.25, rss: 1, lag: 2 } });
  });

  it('survives hostile or malformed data', () => {
    const huge = 'x'.repeat(100_000);
    const d = describeEvent(event('file.write', { path: huge, truncated: true }));
    expect(d.truncated).toBe(true);
    expect(d.summary && 'raw' in d.summary ? d.summary.raw.length : 0).toBe(512);
    expect(() => describeEvent(event('process.exec', { argv: [{ a: 1 }, null, 3] }))).not.toThrow();
    expect(() =>
      describeEvent({ ...event('file.write', {}), data: null as unknown as Record<string, unknown> }),
    ).not.toThrow();
  });
});

describe('helpers', () => {
  it('clip bounds strings', () => {
    expect(clip('abc', 5)).toBe('abc');
    expect(clip('abcdef', 4)).toBe('abc…');
  });
  it('text and num read data defensively', () => {
    expect(text({ a: 1 }, 'a')).toBe('1');
    expect(text({ a: { b: 1 } }, 'a')).toBe('');
    expect(num({ a: '42' }, 'a')).toBe(42);
    expect(num({ a: 'NaN' }, 'a')).toBeUndefined();
    expect(num({ a: Infinity }, 'a')).toBeUndefined();
  });
});
