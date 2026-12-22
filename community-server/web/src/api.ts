// SPDX-License-Identifier: Apache-2.0
// Minimal client of the /v1 REST API. Same-origin only; the session cookie
// is HttpOnly, and the CSRF token is kept in memory and sent on every
// state-changing request.

import type { UndeniaEvent } from '@undenia/ui';

let csrfToken = '';

export function setCsrfToken(token: string): void {
  csrfToken = token;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (method !== 'GET') headers['X-CSRF-Token'] = csrfToken;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const resp = await fetch(path, {
    method,
    headers,
    credentials: 'same-origin',
    cache: 'no-store',
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await resp.text();
  let json: unknown = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = null;
  }
  if (!resp.ok) {
    const err = (json ?? {}) as { error?: string; message?: string };
    throw new ApiError(resp.status, err.error ?? 'http_error', err.message ?? resp.statusText);
  }
  return json as T;
}

export const get = <T>(path: string) => request<T>('GET', path);
export const post = <T>(path: string, body: unknown = {}) => request<T>('POST', path, body);
export const del = <T>(path: string) => request<T>('DELETE', path);

export type Role = 'admin' | 'member';

export interface Me {
  id: number;
  username: string;
  role: Role;
}

export interface SessionInfo {
  user: Me;
  csrf_token: string;
}

export interface Sensor {
  id: string;
  name: string;
  status: 'ok' | 'quarantined' | 'revoked';
  status_reason: string;
  enrolled_at: number;
  last_seen_at: number | null;
  next_seq: number;
  last_checkpoint_seq: number | null;
  unsigned_events: number;
  current_key: string;
  mtls: boolean;
}

export interface Agent {
  id: string;
  name: string;
  first_seen: number;
  last_seen: number;
  events: number;
  last_sensor: string;
  open_alerts: number;
}

export interface StoredEvent {
  pos: number;
  received_at: number;
  entry_hash: string;
  event: UndeniaEvent;
}

export interface EventPage {
  items: StoredEvent[];
  next_cursor: number | null;
}

export interface Alert {
  id: number;
  created_at: number;
  source: 'rule' | 'integrity';
  code: string;
  title: string;
  level: 'informational' | 'low' | 'medium' | 'high' | 'critical';
  sensor: string | null;
  seq: number | null;
  agent_id: string | null;
  details: Record<string, unknown>;
  status: 'open' | 'acknowledged' | 'closed';
  updated_at: number;
  updated_by: string | null;
}

export interface AlertPage {
  items: Alert[];
  next_cursor: number | null;
}

export interface Approval {
  request_id: string;
  sensor: string;
  action: string;
  agent_id: string;
  details: Record<string, unknown>;
  requested_at: number;
  requested_seq: number | null;
  expires_at: number;
  status: 'pending' | 'approved' | 'denied' | 'expired';
  decided_by: string | null;
  decided_at: number | null;
  reason: string;
  recorded_seq: number | null;
}

export interface SensorReport {
  sensor: string;
  first_seq: number | null;
  last_seq: number | null;
  events: number;
  checkpoints: number;
  last_signed_seq: number | null;
  gaps: unknown[];
  declared_gaps: unknown[];
  unsigned: { from: number; to: number }[];
  /** Events from a best-effort capture (SPEC §6 completeness); absent in older reports. */
  best_effort_events?: number;
}

export interface Finding {
  severity: 'incomplete' | 'tampered' | 'info';
  code: string;
  line: number | null;
  sensor: string | null;
  seq: number | null;
  message: string;
}

export interface VerifyReport {
  status: 'intact' | 'incomplete' | 'tampered';
  events: number;
  checkpoints: number;
  sensors: SensorReport[];
  findings: Finding[];
}

export interface Settings {
  version: string;
  edition: string;
  retention_days: number;
  tls_mode: string;
  server_cert_sha256: string | null;
  sensor_ca_sha256: string | null;
  grpc_listen: string | null;
  grpc_client_auth: string;
  anchoring_enabled: boolean;
  anchoring_calendars: string[];
  anchoring_interval_minutes: number;
  sensor_silence_minutes: number;
  approval_timeout_minutes: number;
  session_idle_minutes: number;
  rules_dir: string | null;
  rules_loaded: number;
}

export interface Account {
  id: number;
  username: string;
  role: Role;
  created_at: number;
  disabled: boolean;
}

export interface TokenInfo {
  id: number;
  name: string;
  prefix: string;
  created_at: number;
  expires_at: number;
  last_used_at: number | null;
  revoked_at: number | null;
}

export interface RuleInfo {
  id: string;
  title: string;
  level: string;
  status: string;
  kinds: string[];
  file: string;
  correlation: boolean;
}

export interface RulesResponse {
  dir: string | null;
  rules: RuleInfo[];
  errors: { file: string; error: string }[];
}
