// SPDX-License-Identifier: Apache-2.0
// Type-level check that the plugin matches `@opencode-ai/plugin`. Not part of
// the package. CI installs `@opencode-ai/plugin` at each tested OpenCode
// version (outside the lock file) and runs `pnpm typecheck:opencode`.
import type { Hooks, Plugin } from "@opencode-ai/plugin";

import type { ConnectorHooks } from "../src/core.js";
import { UndeniaPlugin } from "../src/index.js";

export const plugin: Plugin = UndeniaPlugin;
export const hooks = (h: ConnectorHooks): Hooks => h;
