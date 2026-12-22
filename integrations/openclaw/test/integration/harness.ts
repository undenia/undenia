// SPDX-License-Identifier: Apache-2.0
// Shared pieces of the integration tests: a fake OpenAI-compatible provider,
// a fake Undenia sensor (Unix socket) and a runner for `openclaw agent exec`.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { type AddressInfo, createServer as createNetServer, type Server as NetServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

export const PLUGIN_ROOT = resolve(import.meta.dirname, "../..");
export const ANSWER = "ANSWER-MARK-5521 the note was read";

/**
 * Fake provider (Chat Completions, streamed like OpenClaw asks). The last user
 * message holds a directive:
 * - `DO:read:<path>` / `DO:write:<path>`: first a tool call, then a final answer;
 * - `DO:fail`: HTTP 500;
 * - anything else: a final answer.
 */
export class FakeProvider {
  readonly requests: { messages: { role: string; content: unknown }[] }[] = [];
  private server: Server | undefined;
  port = 0;

  async start(): Promise<void> {
    this.server = createServer((req, res) => {
      let body = "";
      req.on("data", (c: Buffer) => (body += c.toString("utf8")));
      req.on("end", () => {
        const parsed = JSON.parse(body || "{}") as { messages?: { role: string; content: unknown }[]; stream?: boolean };
        const messages = parsed.messages ?? [];
        this.requests.push({ messages });
        // Every user message of the (fresh) session: where OpenClaw puts the
        // prompt among its context messages differs between releases.
        const lastUser = JSON.stringify(messages.filter((m) => m.role === "user").map((m) => m.content));
        if (lastUser.includes("DO:fail")) {
          res.writeHead(500, { "content-type": "application/json" });
          res.end(JSON.stringify({ error: { message: "upstream exploded", type: "server_error" } }));
          return;
        }
        const toolDone = messages.some((m) => m.role === "tool");
        const directive = /DO:(read|write):([\w.-]+)/.exec(lastUser);
        const call =
          !toolDone && directive
            ? {
                id: "call_it_1",
                type: "function",
                function: {
                  name: directive[1],
                  arguments: JSON.stringify(directive[1] === "write" ? { path: directive[2], content: "WRITTEN-MARK-8804" } : { path: directive[2] }),
                },
              }
            : undefined;
        const base = { id: `chatcmpl-it-${this.requests.length}`, object: "chat.completion.chunk", created: 1, model: "fake-model" };
        const delta = call ? { role: "assistant", tool_calls: [{ index: 0, ...call }] } : { role: "assistant", content: ANSWER };
        res.writeHead(200, { "content-type": "text/event-stream" });
        res.write(`data: ${JSON.stringify({ ...base, choices: [{ index: 0, delta, finish_reason: null }] })}\n\n`);
        res.write(
          `data: ${JSON.stringify({ ...base, choices: [{ index: 0, delta: {}, finish_reason: call ? "tool_calls" : "stop" }], usage: { prompt_tokens: 12, completion_tokens: 6, total_tokens: 18 } })}\n\n`,
        );
        res.end("data: [DONE]\n\n");
      });
    });
    await new Promise<void>((r) => this.server!.listen(0, "127.0.0.1", r));
    this.port = (this.server.address() as AddressInfo).port;
  }

  async stop(): Promise<void> {
    await new Promise<void>((r) => (this.server ? this.server.close(() => r()) : r()));
  }
}

/** Fake local sensor: newline-delimited JSON over a Unix socket. */
export class FakeSensor {
  readonly lines: string[] = [];
  private server: NetServer | undefined;
  constructor(readonly path: string) {}

  async start(): Promise<void> {
    this.server = createNetServer((s) => {
      let buf = "";
      s.on("data", (d: Buffer) => (buf += d.toString("utf8")));
      s.on("end", () => this.lines.push(...buf.split("\n").filter(Boolean)));
      s.on("error", () => undefined);
    });
    await new Promise<void>((r) => this.server!.listen(this.path, r));
  }

  get events(): any[] {
    return this.lines.map((l) => JSON.parse(l));
  }

  async stop(): Promise<void> {
    await new Promise<void>((r) => (this.server ? this.server.close(() => r()) : r()));
  }
}

export interface RunResult {
  code: number | null;
  stdout: string;
  stderr: string;
  json: any;
  workspace: string;
  ms: number;
}

export function workDir(): string {
  return mkdtempSync(join(tmpdir(), "undenia-openclaw-it-"));
}

/** Run one `openclaw agent exec` turn with the plugin loaded from this package. */
export async function runOpenClaw(opts: {
  bin: string;
  work: string;
  providerPort: number;
  pluginConfig: Record<string, unknown>;
  message: string;
  env?: Record<string, string>;
  allowConversationAccess?: boolean;
}): Promise<RunResult> {
  const workspace = join(opts.work, `ws-${Math.random().toString(36).slice(2)}`);
  mkdirSync(workspace, { recursive: true });
  writeFileSync(join(workspace, "note.txt"), "FILE-MARK-3317 the secret plan of alice\n");
  const home = join(opts.work, "home");
  mkdirSync(home, { recursive: true });
  const config = {
    agents: { defaults: { model: { primary: "fake/fake-model" } } },
    models: {
      mode: "merge",
      providers: {
        fake: {
          baseUrl: `http://127.0.0.1:${opts.providerPort}/v1`,
          apiKey: "fake-local",
          api: "openai-completions",
          models: [
            { id: "fake-model", name: "Fake", reasoning: false, input: ["text"], cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 4096 },
          ],
        },
      },
    },
    plugins: {
      load: { paths: [PLUGIN_ROOT] },
      entries: {
        undenia: { enabled: true, hooks: { allowConversationAccess: opts.allowConversationAccess ?? true }, config: opts.pluginConfig },
      },
    },
  };
  const configPath = join(workspace, "..", `openclaw-${Math.random().toString(36).slice(2)}.json`);
  writeFileSync(configPath, JSON.stringify(config));
  const args = ["agent", "exec", "--config", configPath, "--cwd", workspace, "--model", "fake/fake-model", "--json", opts.message];
  const t0 = Date.now();
  const child = spawn(opts.bin, args, {
    env: { PATH: process.env.PATH ?? "", HOME: home, NO_COLOR: "1", ...opts.env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (d: Buffer) => (stdout += d.toString("utf8")));
  child.stderr.on("data", (d: Buffer) => (stderr += d.toString("utf8")));
  const code = await new Promise<number | null>((r) => child.on("close", r));
  let json: unknown;
  try {
    json = JSON.parse(stdout);
  } catch {
    json = undefined;
  }
  return { code, stdout, stderr, json, workspace, ms: Date.now() - t0 };
}

export function cleanup(path: string): void {
  if (existsSync(path)) rmSync(path, { recursive: true, force: true });
}
