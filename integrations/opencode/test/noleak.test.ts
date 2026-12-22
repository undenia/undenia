// SPDX-License-Identifier: Apache-2.0
// No content leaves the process: arguments, outputs, error messages, prompts
// and permission details never appear in an emitted event.
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { Connector } from "../src/core.js";
import { loadFixtures, MemoryTransport, replay, stringsIn } from "./helpers.js";

type AnyHooks = Record<string, (i?: any, o?: any) => Promise<void>>;

// Content strings: long enough not to collide with ids, kinds or hashes by chance.
const content = fc.string({ minLength: 12, maxLength: 80 }).filter((s) => s.trim().length >= 12 && !/^[A-Za-z0-9_-]+$/.test(s));
const value = fc.oneof(content, fc.array(content, { maxLength: 3 }), fc.dictionary(fc.constantFrom("a", "path", "query", "command"), content));

describe("no content leaks", () => {
  it("property: random tool arguments, outputs, errors and permission details never appear in events", async () => {
    await fc.assert(
      fc.asyncProperty(value, content, content, content, content, fc.boolean(), async (args, output, error, title, pattern, strict) => {
        const transport = new MemoryTransport();
        const connector = new Connector({ transport, flushIntervalMs: 5, strict }, {}, {});
        const hooks = connector.hooks() as unknown as AnyHooks;
        await hooks["chat.message"]!({ sessionID: "s1", agent: "build" }, { message: {}, parts: [{ type: "text", text: title }] });
        await hooks["tool.execute.before"]!({ tool: "bash", sessionID: "s1", callID: "c1" }, { args: { command: args, description: title } });
        await hooks["tool.execute.after"]!(
          { tool: "bash", sessionID: "s1", callID: "c1", args: { command: args } },
          { title, output, metadata: { output, exit: 1, description: title } },
        );
        await hooks["tool.execute.before"]!({ tool: "read", sessionID: "s1", callID: "c2" }, { args: { filePath: pattern } });
        await hooks.event!({
          event: {
            type: "message.part.updated",
            properties: { part: { type: "tool", tool: "read", callID: "c2", sessionID: "s1", state: { status: "error", input: { filePath: pattern }, error } } },
          },
        });
        await hooks.event!({
          event: {
            type: "message.part.updated",
            properties: { part: { type: "tool", tool: "grep", callID: "c3", sessionID: "s1", state: { status: "completed", input: { q: args }, output, metadata: { matches: output } } } },
          },
        });
        await hooks["permission.ask"]!({ id: "per_1", sessionID: "s1", type: "bash", pattern, title, metadata: { command: args } }, { status: "ask" });
        await hooks.event!({
          event: { type: "permission.asked", properties: { id: "per_2", sessionID: "s1", permission: "edit", patterns: [pattern], metadata: { diff: output }, tool: { callID: "c4" } } },
        });
        await hooks.event!({ event: { type: "permission.replied", properties: { sessionID: "s1", requestID: "per_2", reply: "reject" } } });
        await connector.flush();
        const raw = transport.raw.join("\n");
        expect(transport.raw.length).toBeGreaterThanOrEqual(7);
        for (const secret of [...stringsIn(args, 12), output, error, title, pattern]) {
          expect(raw).not.toContain(JSON.stringify(secret).slice(1, -1));
        }
      }),
      { numRuns: 150 },
    );
  });

  it("recorded fixtures: no argument, output, prompt or error string reaches an event", async () => {
    const fixtures = loadFixtures();
    for (const [name, lines] of Object.entries(fixtures.scenarios)) {
      const secrets = new Set<string>();
      for (const l of lines) {
        if (l.hook === "tool.execute.before") stringsIn(l.output.args, 6, secrets);
        if (l.hook === "tool.execute.after") {
          stringsIn(l.input.args, 6, secrets);
          stringsIn(l.output, 6, secrets);
        }
        if (l.hook === "chat.message") for (const p of l.output.parts) if (typeof p.text === "string") secrets.add(p.text);
        if (l.hook === "event") {
          const e = l.input.event;
          const state = e.properties?.part?.state;
          if (state) {
            stringsIn(state.input, 6, secrets);
            if (typeof state.output === "string" && state.output.length >= 6) secrets.add(state.output);
            if (typeof state.error === "string") secrets.add(state.error);
          }
          if (e.type === "permission.asked") stringsIn([e.properties.patterns, e.properties.metadata], 6, secrets);
        }
      }
      for (const marker of ["TOOL-OUT-MARK", "MCP-ARG-MARK", "MCP-RESULT-MARK", "WRITTEN-MARK", "SCENARIO:", "SECRET-FILE", "ANSWER-MARK"]) secrets.add(marker);
      const { transport } = await replay(lines);
      const raw = transport.raw.join("\n");
      for (const s of secrets) {
        // Agent names and OpenCode ids (sessions, calls, permissions) are legitimately present.
        if (["general", "subagent_type"].includes(s) || /^(ses|call|per)_[A-Za-z0-9_]+$/.test(s)) continue;
        expect(raw, `${name}: ${s}`).not.toContain(JSON.stringify(s).slice(1, -1));
      }
    }
  });

  it("the provider key seen by chat.params never reaches an event", async () => {
    const transport = new MemoryTransport();
    const connector = new Connector({ transport, flushIntervalMs: 5 }, {}, {});
    const hooks = connector.hooks() as unknown as AnyHooks;
    await hooks["chat.params"]!(
      { sessionID: "s1", agent: "build", provider: { options: { apiKey: "provider-key-SHOULD-NOT-LEAK" } }, model: {}, message: {} },
      { temperature: 0, options: {} },
    );
    await hooks["tool.execute.before"]!({ tool: "bash", sessionID: "s1", callID: "c1" }, { args: {} });
    await connector.flush();
    expect(transport.raw.join("")).not.toContain("SHOULD-NOT-LEAK");
  });
});
