// SPDX-License-Identifier: Apache-2.0
// Hook payloads captured from real OpenClaw runs (`openclaw agent exec` with a
// fake OpenAI-compatible provider, content replaced by markers), replayed
// through the connector.
import { contentSha256 } from "@undenia/sdk/node";
import { describe, expect, it } from "vitest";

import { hashValue } from "../src/mapping.js";
import { connect, contentMarks, fixture, fixtures, replay } from "./helpers.js";

const VERSIONS = [...new Set(fixtures().map((f) => f.openclaw))];

describe.each(VERSIONS)("OpenClaw %s", (version) => {
  it("a model call with a tool call: request, call, result, response", async () => {
    const f = fixture(version, "ok");
    const { api, transport, handle } = connect();
    await replay(api, f);
    await handle.close();
    const events = transport.events;
    expect(events.map((e) => e.kind)).toEqual(["llm.request", "mcp.call", "mcp.result", "llm.response"]);
    for (const e of events) {
      expect(e.type).toBe("declared");
      expect(e.agent).toEqual({ id: "main", name: "main" });
      expect(e.sdk.name).toBe("undenia-typescript");
      expect(e.data.via).toEqual({ name: "openclaw", version: "2026.12.17" });
      expect(e.data).not.toHaveProperty("source");
      expect(e.data.run_id).toMatch(/^[0-9a-f-]{36}$/);
      expect(e.data.session_id).toBe(e.data.run_id);
    }
    const [req, call, result, res] = events;
    expect(req.data).toMatchObject({ provider: "fake", model: "fake-model", tokens_in: 0, tokens_out: 0, trigger: "user" });
    expect(req.data.request_id).toBe(`${req.data.run_id}:1`);
    expect(res.data.request_id).toBe(req.data.request_id);
    expect(req.data.tools_offered).toBe(3); // fixtures keep three tool definitions
    expect(res.data).toMatchObject({ provider: "fake", model: "fake-model", harness: "openclaw", stop_reason: "stop" });
    expect(res.data.response_id).toMatch(/^chatcmpl-\d+$/);
    expect(res.data.provider_calls).toBe(2); // before and after the tool call
    expect(res.data.tokens_in).toBeGreaterThan(0);
    expect(res.data.tokens_out).toBeGreaterThan(0);
    expect(res.data).not.toHaveProperty("error");
    expect(call.data).toMatchObject({ server: "openclaw:local", tool: "read", call_id: "call_1" });
    expect(result.data).toMatchObject({ server: "openclaw:local", tool: "read", call_id: "call_1" });
    expect(result.data.args_sha256).toBe(call.data.args_sha256);
    expect(result.data).not.toHaveProperty("error");
    expect(result.data).not.toHaveProperty("result_missing");
    expect(typeof result.data.duration_ms).toBe("number");

    // Hashes are those of the captured values, so they can be recomputed.
    const input = f.hooks.find((h) => h.hook === "llm_input")!.event;
    expect(req.data.body_sha256).toBe(
      hashValue({ systemPrompt: input.systemPrompt, prompt: input.prompt, historyMessages: input.historyMessages }),
    );
    const before = f.hooks.find((h) => h.hook === "before_tool_call")!.event;
    expect(call.data.args_sha256).toBe(contentSha256(before.params));
    const after = f.hooks.find((h) => h.hook === "after_tool_call")!.event;
    expect(result.data.result_sha256).toBe(contentSha256(after.result));
  });

  it("a failing provider: every attempt is paired and carries the error type and code only", async () => {
    const f = fixture(version, "fail");
    const { api, transport, handle } = connect();
    await replay(api, f);
    await handle.close();
    const requests = transport.events.filter((e) => e.kind === "llm.request");
    const responses = transport.events.filter((e) => e.kind === "llm.response");
    expect(requests.length).toBeGreaterThan(1); // OpenClaw retries the attempt
    expect(responses.map((e) => e.data.request_id)).toEqual(requests.map((e) => e.data.request_id));
    expect(new Set(requests.map((e) => e.data.request_id)).size).toBe(requests.length);
    for (const r of responses) {
      expect(r.data).toMatchObject({ error: "server_error", error_code: "500", stop_reason: "error", tokens_out: 0, provider_calls: 1 });
    }
    expect(transport.events.some((e) => e.kind.startsWith("mcp."))).toBe(false);
  });

  it("a failing tool: the result carries tool_error and the hash of the message", async () => {
    const f = fixture(version, "missing");
    const { api, transport, handle } = connect();
    await replay(api, f);
    await handle.close();
    const result = transport.events.find((e) => e.kind === "mcp.result");
    const after = f.hooks.find((h) => h.hook === "after_tool_call")!.event;
    expect(result.data).toMatchObject({ error: "tool_error", error_sha256: contentSha256(after.error), tool: "read" });
  });

  it.each(["ok", "fail", "missing"])("no captured content leaves the process (%s)", async (scenario) => {
    const f = fixture(version, scenario);
    const { api, transport, handle } = connect();
    await replay(api, f);
    await handle.close();
    const marks = contentMarks(f);
    expect(marks.length).toBeGreaterThan(3);
    expect(transport.raw.length).toBeGreaterThan(0);
    expect(transport.text).not.toContain("CONTENT-MARK");
  });
});
