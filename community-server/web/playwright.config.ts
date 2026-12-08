// SPDX-License-Identifier: Apache-2.0
import { defineConfig } from '@playwright/test';

const port = Number(process.env.UNDENIA_E2E_PORT ?? 18443);

// Light end-to-end tests of the embedded interface. They start a real
// undenia-server (UNDENIA_SERVER_BIN, default: the debug build) with a
// throw-away data directory, plain HTTP on the loopback interface.
export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  fullyParallel: false,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    trace: 'off',
  },
  webServer: {
    command: 'node e2e/start-server.mjs',
    url: `http://127.0.0.1:${port}/v1/health`,
    reuseExistingServer: false,
    timeout: 60_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
});
