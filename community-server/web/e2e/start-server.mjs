// SPDX-License-Identifier: Apache-2.0
// Starts undenia-server for the end-to-end tests with a fresh data directory.
import { spawn } from 'node:child_process';
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const port = Number(process.env.UNDENIA_E2E_PORT ?? 18443);
const dataDir = join(tmpdir(), 'undenia-e2e');
rmSync(dataDir, { recursive: true, force: true });
mkdirSync(dataDir, { recursive: true, mode: 0o700 });
const config = join(dataDir, 'config.toml');
writeFileSync(
  config,
  [
    `data_dir = ${JSON.stringify(dataDir)}`,
    '[http]',
    `listen = "127.0.0.1:${port}"`,
    '[grpc]',
    'enabled = false',
    '[tls]',
    'mode = "off"',
    '',
  ].join('\n'),
);
const bin =
  process.env.UNDENIA_SERVER_BIN ??
  resolve(process.env.CARGO_TARGET_DIR ?? resolve('../../target'), 'debug/undenia-server');
const child = spawn(bin, ['--config', config, 'serve'], { stdio: 'inherit' });
const stop = () => child.kill('SIGTERM');
process.on('SIGTERM', stop);
process.on('SIGINT', stop);
child.on('exit', (code) => process.exit(code ?? 0));
