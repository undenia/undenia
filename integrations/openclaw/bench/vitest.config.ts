// SPDX-License-Identifier: Apache-2.0
import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

export default defineConfig({
  resolve: {
    alias: { "openclaw/plugin-sdk/plugin-entry": fileURLToPath(new URL("../test/stubs/plugin-entry.ts", import.meta.url)) },
  },
  test: { include: ["bench/**/*.bench-run.ts"], testTimeout: 120_000, silent: false, reporters: ["verbose"] },
});
