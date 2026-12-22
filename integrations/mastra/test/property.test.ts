// SPDX-License-Identifier: Apache-2.0
// Property: no prompt, response, argument, result, error message, metadata or
// request context that Mastra puts on a span ever appears in a declared event.
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { type MastraTracingEvent, UndeniaExporter } from "../src/index.js";
import { capture, MemoryTransport, memoryFactory } from "./helpers.js";

const secret = fc.string({ minLength: 4, maxLength: 40, unit: "grapheme" }).map((s) => `SECRET-${s}`);
const content = fc.oneof(
  secret,
  fc.array(fc.record({ role: fc.constantFrom("system", "user", "assistant", "tool"), content: secret }), { minLength: 1, maxLength: 4 }),
  fc.record({ text: secret, toolCalls: fc.array(fc.record({ toolName: fc.constant("lookup"), args: fc.record({ q: secret }) }), { maxLength: 2 }) }),
  fc.dictionary(fc.constantFrom("query", "path", "body", "note"), secret, { minKeys: 1 }),
);

/** Replace every piece of content in the recorded spans by generated secrets. */
function poison(events: MastraTracingEvent[], pick: () => unknown, message: string): MastraTracingEvent[] {
  return events.map((e) => {
    const span: any = { ...e.exportedSpan };
    if (span.input !== undefined) span.input = pick();
    if (span.output !== undefined) span.output = pick();
    if (span.errorInfo) span.errorInfo = { ...span.errorInfo, message, stack: message, details: { arg: message } };
    span.metadata = { ...(span.metadata ?? {}), user: message, body: pick() };
    span.requestContext = { email: message };
    span.attributes = { ...(span.attributes ?? {}), instructions: message, prompt: message };
    return { type: e.type, exportedSpan: span };
  });
}

describe("no content leaves the process", () => {
  const fixture = capture("1.91.0");
  const old = capture("1.0.0");
  const sources = [...Object.values(fixture.scenarios), ...Object.values(old.scenarios)].map((s) => s.events);

  it("for any content on any recorded span", async () => {
    await fc.assert(
      fc.asyncProperty(fc.constantFrom(...sources), fc.array(content, { minLength: 4, maxLength: 16 }), secret, async (events, pool, message) => {
        let i = 0;
        const pick = () => pool[i++ % pool.length];
        const transport = new MemoryTransport();
        const exporter = new UndeniaExporter({ clientFactory: memoryFactory(transport) });
        for (const e of poison(events, pick, message)) exporter.onTracingEvent(e);
        await exporter.close();
        expect(transport.lines.length).toBeGreaterThan(0);
        expect(transport.raw).not.toContain("SECRET-");
      }),
      { numRuns: 150 },
    );
  });
});
