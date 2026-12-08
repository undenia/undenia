// SPDX-License-Identifier: Apache-2.0
import { expect, test, type APIRequestContext } from '@playwright/test';
import { createHash, generateKeyPairSync, randomBytes, sign, type KeyObject } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

// --- A tiny independent sensor: Evidence Format v1 written in TypeScript -----
// (RFC 8785 for the plain values used here, SHA-256 chain, Ed25519 checkpoint)

function jcs(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(jcs).join(',')}]`;
  if (v !== null && typeof v === 'object') {
    const o = v as Record<string, unknown>;
    return `{${Object.keys(o)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${jcs(o[k])}`)
      .join(',')}}`;
  }
  return JSON.stringify(v);
}

const b64 = (b: Buffer) => b.toString('base64url');
const domain = (prefix: string, payload: string) =>
  Buffer.concat([Buffer.from(prefix), Buffer.from([0]), Buffer.from(payload)]);

function uuid7(): string {
  const b = randomBytes(16);
  b.writeUIntBE(Date.now(), 0, 6);
  b[6] = (b[6]! & 0x0f) | 0x70;
  b[8] = (b[8]! & 0x3f) | 0x80;
  const h = b.toString('hex');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

const time = (ms: number) => new Date(ms).toISOString().replace('Z', '000000Z');

class Sensor {
  readonly id = uuid7();
  private readonly key: KeyObject;
  readonly publicKey: string;
  private seq = 0;
  private prev = b64(Buffer.alloc(32));

  constructor() {
    const { privateKey, publicKey } = generateKeyPairSync('ed25519');
    this.key = privateKey;
    this.publicKey = publicKey.export({ format: 'jwk' }).x as string;
  }

  event(kind: string, data: Record<string, unknown>): string {
    const e = {
      v: 1,
      id: uuid7(),
      sensor: this.id,
      seq: this.seq,
      time: time(Date.now() + this.seq),
      kind,
      agent: { id: 'e2e-agent', name: 'E2E agent' },
      data,
      prev: this.prev,
    };
    const line = jcs(e);
    this.prev = b64(createHash('sha256').update(domain('undenia/v1/entry', line)).digest());
    this.seq += 1;
    return line;
  }

  checkpoint(): string {
    const cp: Record<string, unknown> = {
      v: 1,
      type: 'checkpoint',
      sensor: this.id,
      seq: this.seq - 1,
      head: this.prev,
      time: time(Date.now() + 1000),
      key: this.publicKey,
    };
    cp.sig = b64(sign(null, domain('undenia/v1/checkpoint', jcs(cp)), this.key));
    return jcs(cp);
  }
}

async function csrf(request: APIRequestContext): Promise<string> {
  const s = (await (await request.get('/v1/auth/session')).json()) as { csrf_token: string };
  return s.csrf_token;
}

const PASSWORD = 'a long and memorable passphrase';

test('unauthenticated API calls are refused and headers are strict', async ({ request }) => {
  expect((await request.get('/v1/events')).status()).toBe(401);
  expect((await request.post('/v1/verify', { data: {} })).status()).toBe(401);
  const home = await request.get('/');
  const csp = home.headers()['content-security-policy'] ?? '';
  expect(csp).toContain("script-src 'self'");
  expect(csp).not.toContain('unsafe-inline');
  expect(home.headers()['x-frame-options']).toBe('DENY');
});

test('first run, evidence, verification, approval and languages', async ({ page }) => {
  const problems: string[] = [];
  page.on('console', (m) => {
    if (m.type() === 'error' && !m.text().includes('401')) problems.push(m.text());
  });
  page.on('pageerror', (e) => problems.push(e.message));

  // First run: create the administrator with the setup token.
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Create the first administrator' })).toBeVisible();
  const token = readFileSync(join(tmpdir(), 'undenia-e2e', 'setup-token'), 'utf8');
  await page.getByLabel('Setup token').fill(token);
  await page.getByLabel('Username').fill('admin');
  await page.getByLabel(/^Password/).fill(PASSWORD);
  await page.getByLabel('Confirm the password').fill(PASSWORD);
  await page.getByRole('button', { name: 'Create and sign in' }).click();
  await expect(page.getByRole('heading', { name: 'Agents and sensors' })).toBeVisible();

  // A sensor enrols and sends a signed batch.
  const api = page.request;
  const enrol = await api.post('/v1/enrollment-tokens', {
    headers: { 'X-CSRF-Token': await csrf(api) },
    data: { name: 'e2e laptop' },
  });
  expect(enrol.ok()).toBeTruthy();
  const sensor = new Sensor();
  const enrolled = await api.post('/v1/enroll', {
    data: { token: (await enrol.json()).token, sensor_id: sensor.id, name: 'e2e laptop', public_key: sensor.publicKey },
  });
  expect(enrolled.ok()).toBeTruthy();
  const ingestToken = (await enrolled.json()).ingest_token as string;
  const lines = [
    sensor.event('process.exec', { pid: 10, ppid: 1, path: '/usr/bin/git', argv: ['git', 'push'], uid: 1000, cwd: '/src' }),
    sensor.event('file.write', { pid: 10, path: '/src/README.md' }),
    sensor.event('approval.requested', { request_id: 'e2e-1', action: 'deploy to production', approver: '', decision: '' }),
  ];
  lines.push(sensor.checkpoint());
  const ingest = await api.post('/v1/ingest', {
    headers: { Authorization: `Bearer ${ingestToken}`, 'Content-Type': 'application/x-ndjson' },
    data: `${lines.join('\n')}\n`,
  });
  expect(ingest.status(), await ingest.text()).toBe(200);

  // Timeline.
  await page.getByRole('link', { name: 'Timeline' }).click();
  await expect(page.getByText('File written')).toBeVisible();
  await expect(page.getByText('Process started')).toBeVisible();

  // Verification of the stored chain.
  await page.getByRole('link', { name: 'Verification' }).click();
  await page.getByRole('button', { name: 'Verify now' }).click();
  await expect(page.getByText('Verified', { exact: true })).toBeVisible();

  // Approval.
  await page.getByRole('link', { name: 'Approvals' }).click();
  await expect(page.getByRole('heading', { name: 'deploy to production' })).toBeVisible();
  await page.getByRole('button', { name: 'Approve' }).first().click();
  const dialog = page.getByRole('alertdialog');
  await dialog.getByLabel('Reason').fill('release 1.2 validated');
  await dialog.getByRole('button', { name: 'Approve' }).click();
  await expect(page.getByText('Action approved.')).toBeVisible();
  const decided = await api.get('/v1/sensor/approvals/e2e-1', { headers: { Authorization: `Bearer ${ingestToken}` } });
  expect((await decided.json()).status).toBe('approved');

  // Export links and languages.
  await page.getByRole('link', { name: 'Export' }).click();
  await expect(page.getByRole('link', { name: 'Public keys' })).toHaveAttribute('href', '/v1/export/keys');
  await page.getByLabel('Language').selectOption('fr');
  await expect(page.getByRole('link', { name: 'Chronologie' })).toBeVisible();
  await page.getByLabel('Langue').selectOption('es');
  await expect(page.getByRole('link', { name: 'Cronología' })).toBeVisible();

  // Sign out.
  await page.getByRole('button', { name: 'Cerrar sesión' }).click();
  await expect(page.getByRole('heading', { name: 'Iniciar sesión' })).toBeVisible();
  expect((await api.get('/v1/events')).status()).toBe(401);

  expect(problems).toEqual([]);
});
