// SPDX-License-Identifier: Apache-2.0
import type { UndeniaEvent } from '../src/events/types';

const sensor = '01938a6e-7c00-7000-8000-000000000001';
const agent = { id: 'claude-code@build-runner-07', name: 'claude-code' };
const zero = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';

let seq = 0;
export function event(
  kind: string,
  data: Record<string, unknown>,
  time = '2026-12-08T16:21:00.123456789Z',
): UndeniaEvent {
  const s = seq++;
  return {
    v: 1,
    id: `01938a6e-7c00-7000-8000-${String(s).padStart(12, '0')}`,
    sensor,
    seq: s,
    time,
    kind,
    agent,
    data,
    prev: zero,
  };
}

export const sampleEvents: UndeniaEvent[] = [
  event('sensor.started', { version: '0.1.0', host: 'build-runner-07', os: 'linux' }),
  event('process.exec', {
    pid: 4242,
    ppid: 1,
    path: '/usr/bin/rm',
    argv: ['rm', '-rf', '/var/log/agent run.log'],
    uid: 1000,
    cwd: '/home/agent',
  }),
  event('process.exit', { pid: 4242, code: 1 }),
  event('file.write', { pid: 4242, path: '/home/agent/app.py' }),
  event('file.rename', { pid: 4242, path: '/tmp/a', new_path: '/tmp/b' }),
  event('net.connect', { pid: 4242, proto: 'tcp', dst_ip: '2001:db8::1', dst_port: 443 }),
  event('llm.request', {
    provider: 'anthropic',
    model: 'claude-opus',
    request_id: 'r1',
    body_sha256: 'x',
    tokens_in: 1234,
    tokens_out: 0,
  }),
  event('mcp.call', {
    server: 'github',
    tool: 'create_pull_request',
    call_id: 'c1',
    args_sha256: 'x',
    result_sha256: '',
  }),
  event('approval.decided', {
    request_id: 'a1',
    action: 'drop database prod',
    approver: 'alice@example.com',
    decision: 'denied',
  }),
  event('sensor.gap', { from_seq: 10, to_seq: 12, reason: 'buffer overflow' }),
  event('sensor.health', { cpu_pct_x100: 1234, rss_bytes: 1048576, buffer_bytes: 0, send_lag_ms: 15 }),
  event('vendor.custom', { anything: true }),
];
