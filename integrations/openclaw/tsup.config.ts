// SPDX-License-Identifier: Apache-2.0
import { defineConfig } from "tsup";

export default defineConfig({
  entry: { index: "src/index.ts" },
  format: ["esm"],
  dts: true,
  sourcemap: true,
  clean: true,
  target: "node24",
  platform: "node",
  // Resolved at run time: the SDK from this package's dependencies, the
  // plugin SDK from the OpenClaw host that loads the plugin.
  external: ["@undenia/sdk", /^@undenia\/sdk\//, /^openclaw\//, /^node:/],
  splitting: false,
  treeshake: true,
});
