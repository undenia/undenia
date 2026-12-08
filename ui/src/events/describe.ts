// SPDX-License-Identifier: Apache-2.0
import type { MessageId } from '../i18n';
import type { Tone } from '../components/Badge';
import type { UndeniaEvent } from './types';

/** Longest string shown for a single value; the full value stays in the event. */
export const MAX_DISPLAY_LENGTH = 512;

type Values = Record<string, string | number>;

export interface EventDescription {
  /** Message id of the translated kind label. */
  kindLabel: MessageId;
  kindValues?: Values;
  /** Either a translated summary or a raw technical string (paths, commands). */
  summary?: { id: MessageId; values: Values } | { raw: string };
  tone: Tone;
  truncated: boolean;
}

const kindLabels: Record<string, MessageId> = {
  'process.exec': 'ui.timeline.kind.process.exec',
  'process.exit': 'ui.timeline.kind.process.exit',
  'file.open': 'ui.timeline.kind.file.open',
  'file.write': 'ui.timeline.kind.file.write',
  'file.delete': 'ui.timeline.kind.file.delete',
  'file.rename': 'ui.timeline.kind.file.rename',
  'net.connect': 'ui.timeline.kind.net.connect',
  'llm.request': 'ui.timeline.kind.llm.request',
  'llm.response': 'ui.timeline.kind.llm.response',
  'mcp.call': 'ui.timeline.kind.mcp.call',
  'mcp.result': 'ui.timeline.kind.mcp.result',
  'approval.requested': 'ui.timeline.kind.approval.requested',
  'approval.decided': 'ui.timeline.kind.approval.decided',
  'sensor.started': 'ui.timeline.kind.sensor.started',
  'sensor.stopped': 'ui.timeline.kind.sensor.stopped',
  'sensor.key_rotated': 'ui.timeline.kind.sensor.key_rotated',
  'sensor.gap': 'ui.timeline.kind.sensor.gap',
  'sensor.health': 'ui.timeline.kind.sensor.health',
};

/** Bounds a string for display. */
export function clip(value: string, max = MAX_DISPLAY_LENGTH): string {
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

/** Reads a data member as display text, whatever its JSON type. */
export function text(data: Record<string, unknown>, key: string): string {
  const value = data[key];
  if (typeof value === 'string') return clip(value);
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return '';
}

/** Reads a data member as a finite number, or `undefined`. */
export function num(data: Record<string, unknown>, key: string): number | undefined {
  const value = data[key];
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) return Number(value);
  return undefined;
}

/** Quotes an argument for display when it contains whitespace or quotes. */
function quoteArg(arg: string): string {
  return /^[\w@%+=:,./-]+$/.test(arg) ? arg : `'${arg.replace(/'/g, `'\\''`)}'`;
}

function commandLine(data: Record<string, unknown>): string {
  const argv = data.argv;
  if (Array.isArray(argv) && argv.length > 0) {
    return clip(
      argv
        .slice(0, 256)
        .map((a) => quoteArg(typeof a === 'string' ? a : String(a)))
        .join(' '),
    );
  }
  return text(data, 'path');
}

function endpoint(data: Record<string, unknown>): string {
  const host = text(data, 'dst_host') || text(data, 'dst_ip');
  const port = text(data, 'dst_port');
  const proto = text(data, 'proto');
  const hostPart = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host;
  return `${hostPart}${port ? `:${port}` : ''}${proto ? ` (${proto})` : ''}`;
}

function shortKey(key: string): string {
  return key.length > 16 ? `${key.slice(0, 12)}…` : key;
}

/** Maps an event to what the timeline shows. Pure, so it is easy to test. */
export function describeEvent(event: UndeniaEvent): EventDescription {
  const data = event.data && typeof event.data === 'object' ? event.data : {};
  const truncated = data.truncated === true;
  const base = { truncated, tone: 'neutral' as Tone };
  // Own properties only: a kind such as `constructor` must not hit Object.prototype.
  const kindLabel = Object.hasOwn(kindLabels, event.kind) ? kindLabels[event.kind] : undefined;
  if (!kindLabel) {
    return { ...base, kindLabel: 'ui.timeline.kind.unknown', kindValues: { kind: clip(String(event.kind), 64) } };
  }
  const d = { ...base, kindLabel };

  switch (event.kind) {
    case 'process.exec':
      return { ...d, summary: { raw: commandLine(data) } };
    case 'process.exit': {
      const code = num(data, 'code');
      return {
        ...d,
        tone: code !== undefined && code !== 0 ? 'warning' : 'neutral',
        summary: {
          id: 'ui.timeline.summary.processExit',
          values: { pid: text(data, 'pid'), code: text(data, 'code') },
        },
      };
    }
    case 'file.open':
    case 'file.write':
      return { ...d, summary: { raw: text(data, 'path') } };
    case 'file.delete':
      return { ...d, tone: 'warning', summary: { raw: text(data, 'path') } };
    case 'file.rename':
      return {
        ...d,
        summary: {
          id: 'ui.timeline.summary.rename',
          values: { path: text(data, 'path'), newPath: text(data, 'new_path') },
        },
      };
    case 'net.connect':
      return { ...d, summary: { raw: endpoint(data) } };
    case 'llm.request':
    case 'llm.response':
      return {
        ...d,
        tone: 'info',
        summary: {
          id: 'ui.timeline.summary.llm',
          values: {
            provider: text(data, 'provider'),
            model: text(data, 'model'),
            tokensIn: num(data, 'tokens_in') ?? 0,
            tokensOut: num(data, 'tokens_out') ?? 0,
          },
        },
      };
    case 'mcp.call':
    case 'mcp.result':
      return {
        ...d,
        tone: 'info',
        summary: { id: 'ui.timeline.summary.mcp', values: { server: text(data, 'server'), tool: text(data, 'tool') } },
      };
    case 'approval.requested':
      return {
        ...d,
        tone: 'accent',
        summary: { id: 'ui.timeline.summary.approvalRequested', values: { action: text(data, 'action') } },
      };
    case 'approval.decided': {
      const decision = text(data, 'decision');
      return {
        ...d,
        tone: decision === 'denied' ? 'danger' : decision === 'approved' ? 'success' : 'neutral',
        summary: {
          id: 'ui.timeline.summary.approvalDecided',
          // ICU `select` keys must be identifiers; anything else falls into `other`.
          values: { decision: decision || '-', approver: text(data, 'approver'), action: text(data, 'action') },
        },
      };
    }
    case 'sensor.started':
    case 'sensor.stopped':
      return {
        ...d,
        tone: event.kind === 'sensor.stopped' ? 'warning' : 'neutral',
        summary: {
          id: 'ui.timeline.summary.sensor',
          values: { version: text(data, 'version'), host: text(data, 'host'), os: text(data, 'os') },
        },
      };
    case 'sensor.key_rotated':
      return {
        ...d,
        summary: { id: 'ui.timeline.summary.keyRotated', values: { key: shortKey(text(data, 'new_key')) } },
      };
    case 'sensor.gap':
      return {
        ...d,
        tone: 'warning',
        summary: {
          id: 'ui.timeline.summary.gap',
          values: { from: num(data, 'from_seq') ?? 0, to: num(data, 'to_seq') ?? 0, reason: text(data, 'reason') },
        },
      };
    case 'sensor.health':
      return {
        ...d,
        summary: {
          id: 'ui.timeline.summary.health',
          values: {
            cpu: (num(data, 'cpu_pct_x100') ?? 0) / 10000,
            rss: num(data, 'rss_bytes') ?? 0,
            lag: num(data, 'send_lag_ms') ?? 0,
          },
        },
      };
    default:
      return d;
  }
}
