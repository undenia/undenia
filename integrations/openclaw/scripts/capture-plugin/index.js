// SPDX-License-Identifier: Apache-2.0
// Development tool only: writes raw hook payloads (with content!) to the file
// named by the `out` setting or CAPTURE_OUT. Scrub them with scripts/scrub-fixtures.mjs.
import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import { appendFileSync } from "node:fs";
const hooks = ["llm_input","llm_output","before_tool_call","after_tool_call","model_call_started","model_call_ended","session_start","session_end","agent_end","gateway_start","gateway_stop"];
export default definePluginEntry({
  id: "undenia-capture", name: "Undenia capture (fixtures)", description: "Writes every hook payload to a JSON-lines file, to build test fixtures.",
  configSchema: { safeParse: (v) => ({ success: true, data: v }), jsonSchema: { type: "object", additionalProperties: true } },
  register(api) {
    const out = (api.pluginConfig && api.pluginConfig.out) || process.env.CAPTURE_OUT;
    appendFileSync(out, JSON.stringify({ registered: true, version: api.version, keys: Object.keys(api) }) + "\n");
    for (const h of hooks) api.on(h, (event, ctx) => {
      let e; try { e = JSON.parse(JSON.stringify(event)); } catch { e = String(event); }
      let c = {}; for (const [k,v] of Object.entries(ctx||{})) { if (typeof v !== "function") { try { c[k] = JSON.parse(JSON.stringify(v)); } catch { c[k] = String(v); } } else c[k]="[fn]"; }
      appendFileSync(out, JSON.stringify({ hook: h, event: e, ctx: c }) + "\n");
    });
  },
});
