#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * End-to-end check of the Cline connector (#71).
 *
 * Starts, on loopback only, and runs the real Cline CLI headless against it:
 *
 *     cline ──(gateway token)──▶ undenia-gateway ──▶ fake OpenAI provider
 *       │  ├─ MCP server ─▶ undenia-gateway mcp-stdio ─▶ fake MCP server
 *       │  └─ built-in tools (commands, files) run inside Cline
 *       └─ PreToolUse / PostToolUse ─▶ undenia-cline-hooks ─▶ TLS terminator ─▶ /v1/declared
 *
 * The provider and the MCP server are configured the way the documentation
 * says (provider base URL = the gateway, `undenia-gateway mcp-config --client
 * cline`); the hooks by `undenia-cline-hooks install`. A second set of hooks
 * records every payload Cline sends, so the hashes in the export can be
 * compared with what Cline really passed. Scenarios:
 *
 * 1. `post` mode: a command, a failing command, a file write, a missing file
 *    read, and a call to the gateway-routed MCP server (not declared twice);
 * 2. `pre-and-post` mode: `mcp.call` declared before the tool runs;
 * 3. strict mode with Undenia down: the task is stopped before the tool runs;
 * 4. declared endpoint down (default mode): Cline is not broken nor held up,
 *    the loss is logged and counted;
 * 5. broken hook configuration: Cline is not broken;
 * 6. a failed model call: recorded by the gateway with the provider's status.
 *
 * The gateway journal is exported, checked with `undenia-verify`,
 * `undenia-verify-py` and `undenia-verify-js`, and the script asserts which
 * events are there, that the declared hashes match the captured payloads, and
 * that no prompt, argument, result, path, key or token leaked.
 *
 * Usage (from integrations/cline, after `cargo build -p undenia-gateway -p undenia-verify`,
 * `pnpm build` here and in sdks/typescript, and `uv sync` in sdks/python):
 *
 *     CLINE_BIN=/path/to/cline node e2e/run.mjs --bin-dir ../../target/debug [--fixtures test/fixtures]
 *
 * `--fixtures DIR` writes the captured payloads, content replaced, to
 * `DIR/cline-<version>.json` (the unit tests' fixtures). Exit code 0 when
 * every check passes.
 */
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, openSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import tls from "node:tls";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

import { contentSha256 } from "@undenia/sdk";

import { globalHooksDir } from "../dist/index.js";
import { captureHooks, clineInfo, configureProvider, makeHome, readJsonl, runCline, writeMcpSettings } from "../test/support/cline.mjs";
import {
  ANSWER_TEXT,
  FILE_CONTENT,
  FILE_NAME,
  MCP_ARG,
  MCP_RESULT,
  MISSING_FILE,
  SHELL_OUT,
  STRICT_FILE,
  startFakeProvider,
} from "../test/support/fake-provider.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const pkgDir = resolve(here, "..");
const repo = resolve(pkgDir, "..", "..");
const cliJs = join(pkgDir, "dist", "cli.js");
const fakeMcp = join(pkgDir, "test", "support", "fake-mcp.mjs");
const PROVIDER_KEY = "provider-key-TEST-0071";
const PROMPT = "PROMPT-MARK-5170 tidy the payroll folder";
const REPLACED = "<content replaced>";

const { values: args } = parseArgs({ options: { "bin-dir": { type: "string" }, keep: { type: "boolean" }, fixtures: { type: "string" } } });
if (!args["bin-dir"]) {
  console.error("usage: CLINE_BIN=... node e2e/run.mjs --bin-dir <dir with undenia-gateway and undenia-verify> [--fixtures DIR]");
  process.exit(3);
}
const gatewayBin = resolve(args["bin-dir"], "undenia-gateway");
const verifyBin = resolve(args["bin-dir"], "undenia-verify");

function check(condition, message) {
  console.log(`${condition ? "ok  " : "FAIL"} ${message}`);
  if (!condition) process.exit(1);
}

function freePort() {
  return new Promise((res) => {
    const s = net.createServer();
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
  });
}

async function waitPort(port, timeoutMs = 60_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await new Promise((res) => {
      const s = net.connect(port, "127.0.0.1", () => {
        s.destroy();
        res(true);
      });
      s.on("error", () => res(false));
    });
    if (ok) return;
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`timeout waiting for port ${port}`);
}

/** HTTPS on tlsPort forwarded to plain HTTP on targetPort: the SDK only talks HTTPS to a gateway. */
function tlsTerminator(cert, key, tlsPort, targetPort) {
  const server = tls.createServer({ cert, key, minVersion: "TLSv1.3" }, (client) => {
    const upstream = net.connect(targetPort, "127.0.0.1");
    client.pipe(upstream).pipe(client);
    const done = () => {
      client.destroy();
      upstream.destroy();
    };
    client.on("error", done);
    upstream.on("error", done);
  });
  return new Promise((res) => server.listen(tlsPort, "127.0.0.1", () => res(server)));
}

const info = clineInfo();
const legacy = info.flavor === "legacy";
console.log(`cline ${info.version} (${legacy ? "legacy core, the hook format of Cline for VS Code" : "SDK runtime"})`);
check(existsSync(cliJs), "the package is built (pnpm build)");
const work = mkdtempSync(join(tmpdir(), "undenia-cline-e2e-"));
console.log(`work directory: ${work}`);

const current = { proj: "." };
const provider = await startFakeProvider({ key: PROVIDER_KEY, workdir: () => current.proj });
const [gwPort, adminPort, tlsPort, deadPort] = [await freePort(), await freePort(), await freePort(), await freePort()];
const certFile = join(work, "cert.pem");
const keyFile = join(work, "key.pem");
execFileSync(
  "openssl",
  [
    "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=localhost", "-days", "1",
    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-keyout", keyFile, "-out", certFile,
  ],
  { stdio: "ignore" },
);
const terminator = await tlsTerminator(readFileSync(certFile), readFileSync(keyFile), tlsPort, gwPort);

const keygen = () => execFileSync(gatewayBin, ["keygen"], { encoding: "utf8" }).trim();
const gwEnv = {
  ...process.env,
  UNDENIA_GATEWAY_SIGNING_KEY: keygen(),
  UNDENIA_GATEWAY_TOKEN_KEY: keygen(),
  UNDENIA_GATEWAY_ADMIN_TOKEN: keygen() + keygen(),
  FAKE_PROVIDER_KEY: PROVIDER_KEY,
};
const gwCfg = join(work, "gateway.yaml");
writeFileSync(
  gwCfg,
  `listen: 127.0.0.1:${gwPort}
admin_listen: 127.0.0.1:${adminPort}
data_dir: ${join(work, "gateway-data")}
identity:
  signing_key: { env: UNDENIA_GATEWAY_SIGNING_KEY }
auth:
  token_key: { env: UNDENIA_GATEWAY_TOKEN_KEY }
admin:
  token: { env: UNDENIA_GATEWAY_ADMIN_TOKEN }
upstreams:
  - name: openai
    kind: openai
    base_url: ${provider.url}
    api_key: { env: FAKE_PROVIDER_KEY }
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
`,
);
const AGENT = "cline-e2e";
const token = execFileSync(gatewayBin, ["token", "--config", gwCfg, "--agent", AGENT, "--name", "Cline (e2e)", "--ttl", "3600"], {
  encoding: "utf8",
  env: gwEnv,
}).trim();
check(token.length > 20, "gateway token issued");
const tokenFile = join(work, "token");
writeFileSync(tokenFile, token, { mode: 0o600 });

const gatewayUrl = `http://127.0.0.1:${gwPort}`;
const endpoint = `https://localhost:${tlsPort}`;
const mcpSnippet = execFileSync(
  gatewayBin,
  ["mcp-config", "--client", "cline", "--server", "records", "--gateway", gatewayUrl, "--token-file", tokenFile, "--bin", gatewayBin, "--", process.execPath, fakeMcp],
  { encoding: "utf8" },
)
  .split("\n")
  .filter((l) => !l.startsWith("#"))
  .join("\n");
const mcpSettings = JSON.parse(mcpSnippet);

const hooks = (h, sub, extra = [], env = h.env) => {
  const out = execFileSync(process.execPath, [cliJs, sub, ...extra], { env, encoding: "utf8" });
  return out.trim();
};

/** One isolated Cline home with the provider, the MCP server, our hooks and a capturing set. */
function prepare(name, model, agent, extra = []) {
  const h = makeHome(work, name);
  h.env.UNDENIA_CA_FILE = certFile;
  configureProvider(info, h, { baseUrl: `${gatewayUrl}/openai/v1`, key: token, model });
  const mcpFile = writeMcpSettings(h, mcpSettings);
  // Cline CLI 3.x reads ~/Documents/Cline/Hooks; the legacy core (Cline for VS Code, CLI 2.x) reads
  // <Documents>/Cline/Hooks, its Documents folder found as `install` finds it by default.
  h.hooksDir = legacy ? globalHooksDir(h.env) : join(h.home, "Documents", "Cline", "Hooks");
  const out = hooks(h, "install", [
    ...(legacy ? [] : ["--hooks-dir", h.hooksDir]),
    "--endpoint", endpoint,
    "--token-file", tokenFile,
    "--agent-id", agent,
    "--cline-version", info.version,
    "--mcp-settings", mcpFile,
    ...extra,
  ]);
  console.log(out);
  check(existsSync(join(h.hooksDir, "PostToolUse")), `[${name}] hooks installed in ${h.hooksDir}`);
  // The capturing set goes to another directory Cline reads.
  const captureDir = legacy ? join(h.home, "capture-hooks") : join(h.home, ".cline", "hooks");
  h.capture = captureHooks(captureDir);
  h.captureDir = captureDir;
  h.mcpFile = mcpFile;
  current.proj = h.proj;
  return h;
}

const run = (h, timeoutMs = 180_000) => {
  current.proj = h.proj;
  return runCline(info, h, { prompt: PROMPT, hooksDir: legacy ? h.captureDir : undefined, timeoutMs });
};

const gwLog = openSync(join(work, "gateway.log"), "w");
const gateway = spawn(gatewayBin, ["serve", "--config", gwCfg], { env: gwEnv, stdio: ["ignore", gwLog, gwLog] });
await waitPort(gwPort);

const captured = {};

// 1. post mode
const post = prepare("post", "fake-tools", "cline-post");
check(hooks(post, "check", ["--gateway", gatewayUrl, "--mcp-settings", post.mcpFile]).includes("all checks passed"), "[post] undenia-cline-hooks check passes");
check(!readFileSync(join(post.hooksDir, "PostToolUse"), "utf8").includes(token), "[post] the token is not written to the hook files");
check(readFileSync(join(post.home, ".config", "undenia", "cline-hooks.json"), "utf8").includes('"records"'), "[post] the gateway-routed MCP server is recorded as skipped");
let r = await run(post);
console.log(r.out.slice(-1500));
check(r.code === 0, `[post] cline succeeds (${r.took.toFixed(1)} s)`);
check(readFileSync(join(post.proj, FILE_NAME), "utf8").trim() === FILE_CONTENT, "[post] the file was written");
captured.post = readJsonl(post.capture);
check(captured.post.length >= 10, `[post] ${captured.post.length} hook payloads captured`);

// 2. pre-and-post mode
const pre = prepare("pre", "fake-one", "cline-pre", ["--mode", "pre-and-post"]);
r = await run(pre);
check(r.code === 0, `[pre] cline succeeds (${r.took.toFixed(1)} s)`);
captured.pre = readJsonl(pre.capture);

// 3. strict mode, Undenia down: the task stops before the tool runs
const strict = prepare("strict", "fake-strict", "cline-strict", ["--strict", "--timeout-ms", "1000"]);
writeFileSync(
  join(strict.home, ".config", "undenia", "cline-hooks.json"),
  JSON.stringify({ ...JSON.parse(readFileSync(join(strict.home, ".config", "undenia", "cline-hooks.json"), "utf8")), endpoint: `https://localhost:${deadPort}` }),
);
// Cline CLI 2.x waits for the user after a cancelled task: it is stopped after 45 s.
r = await run(strict, legacy ? 45_000 : 180_000);
console.log(r.out.slice(-800));
check(!existsSync(join(strict.proj, STRICT_FILE)), `[strict] the tool did not run when Undenia was down (${r.took.toFixed(1)} s)`);
check(/Undenia strict mode|"reason":"aborted"|\[YOLO MODE\]/.test(r.out) || r.code !== 0, `[strict] Cline stopped the task (exit ${r.code})`);

// 4. declared endpoint down, default mode: Cline is not broken nor held up
const down = prepare("down", "fake-one", "cline-down", ["--timeout-ms", "1000"]);
const downCfg = join(down.home, ".config", "undenia", "cline-hooks.json");
writeFileSync(downCfg, JSON.stringify({ ...JSON.parse(readFileSync(downCfg, "utf8")), endpoint: `https://localhost:${deadPort}` }));
r = await run(down);
check(r.code === 0, `[down] cline still succeeds (${r.took.toFixed(1)} s)`);
check(r.took < 60, "[down] cline is not held up by the hook");
const downLog = join(down.home, ".local", "state", "undenia", "cline-hooks.log");
// Some Cline releases exit without waiting for the last PostToolUse hook: give it time to finish.
for (let i = 0; i < 40 && !existsSync(downLog); i++) await new Promise((res) => setTimeout(res, 250));
await new Promise((res) => setTimeout(res, 500));
const downText = existsSync(downLog) ? readFileSync(downLog, "utf8") : "";
console.log(downText.trim());
check(/"dropped":2/.test(downText), "[down] the loss is logged (no content)");
check(!downText.includes(SHELL_OUT) && !downText.includes("ARG-MARK"), "[down] the log holds no content");
const dropped = join(down.home, ".local", "state", "undenia", "cline-hooks.dropped");
const lost = (downText.match(/"dropped":2/g) ?? []).length * 2;
const counted = existsSync(dropped) ? readFileSync(dropped, "utf8").split("\n").filter(Boolean).reduce((a, b) => a + Number(b), 0) : 0;
check(lost >= 2 && counted === lost, `[down] the loss is counted (${counted} events, carried from one hook run to the next)`);

// 5. broken configuration
const broken = prepare("broken", "fake-one", "cline-broken");
writeFileSync(join(broken.home, ".config", "undenia", "cline-hooks.json"), "{not json");
r = await run(broken);
check(r.code === 0, `[broken] cline still succeeds (${r.took.toFixed(1)} s)`);
const brokenLog = join(broken.home, ".local", "state", "undenia", "cline-hooks.log");
// As above: the last hook may still be running when Cline exits.
const brokenText = () => (existsSync(brokenLog) ? readFileSync(brokenLog, "utf8") : "");
for (let i = 0; i < 40 && !brokenText().includes("ConfigError"); i++) await new Promise((res) => setTimeout(res, 250));
check(brokenText().includes("ConfigError"), "[broken] the configuration error is logged");

// 6. failed model call
const fail = prepare("fail", "fake-fail", "cline-fail");
r = await run(fail);
check(r.code !== 0 || /500|error/i.test(r.out), `[fail] the failed model call is reported by Cline (exit ${r.code}, ${r.took.toFixed(1)} s)`);
check(r.took < 170, "[fail] cline gives up");

await new Promise((res) => setTimeout(res, 3000)); // gateway checkpoint (1 s)
gateway.kill("SIGTERM");
await new Promise((res) => gateway.on("exit", res));
terminator.close();
await provider.close();

/** Replace every string of a value, except type tags and Cline's fixed "Command exited with code N". */
function deepScrub(value, key) {
  if (typeof value === "string") return key === "type" || (key === "error" && SDK_EXIT.test(value)) ? value : REPLACED;
  if (Array.isArray(value)) return value.map((v) => deepScrub(v, key));
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, deepScrub(v, k)]));
  return value;
}

/** A captured payload with every argument, result, error, path and the user id replaced. */
function scrub(payload, home) {
  const text = JSON.stringify(payload).replaceAll(home, "/home/user").replaceAll(work, "/tmp/work");
  const out = JSON.parse(text);
  // Argument names are kept, values replaced; MCP server and tool names are configuration labels, kept.
  const replaceValues = (o) =>
    o && typeof o === "object" && !Array.isArray(o)
      ? Object.fromEntries(Object.entries(o).map(([k, v]) => [k, ["server_name", "tool_name"].includes(k) ? v : REPLACED]))
      : REPLACED;
  if (out.preToolUse?.parameters) out.preToolUse.parameters = replaceValues(out.preToolUse.parameters);
  if (out.postToolUse) {
    if (out.postToolUse.parameters) out.postToolUse.parameters = replaceValues(out.postToolUse.parameters);
    const res = out.postToolUse.result;
    if (typeof res === "string") {
      // Keep Cline's fixed status wording (first line of a command result, the tool error prefix), nothing else.
      out.postToolUse.result = res.startsWith("Command ") ? res.split("\n")[0] : res.startsWith(TOOL_ERROR) ? `${TOOL_ERROR} ${REPLACED}` : REPLACED;
    }
  }
  for (const key of ["tool_call", "tool_result"]) {
    const rec = out[key];
    if (!rec) continue;
    if (rec.input !== undefined) rec.input = replaceValues(rec.input);
    if (rec.output !== undefined) rec.output = deepScrub(rec.output, "output");
    if (typeof rec.error === "string") rec.error = REPLACED;
  }
  if (typeof out.userId === "string") out.userId = "<user id replaced>";
  if (out.workspaceInfo) out.workspaceInfo = { rootPath: "/home/user/project", hint: "project" };
  return out;
}
const SDK_EXIT = /^(Command failed: )?Command exited with code \d+$/;
const TOOL_ERROR = "The tool execution failed with the following error:";

if (args.fixtures) {
  mkdirSync(args.fixtures, { recursive: true });
  const fixture = {
    cline_version: info.version,
    flavor: info.flavor,
    scenarios: Object.fromEntries(Object.entries(captured).map(([name, payloads]) => [name, payloads.map((p) => scrub(p, join(work, name)))])),
  };
  const path = join(args.fixtures, `cline-${info.version}.json`);
  writeFileSync(path, `${JSON.stringify(fixture, null, 2)}\n`);
  console.log(`wrote ${path}`);
}

const exportFile = join(work, "export.jsonl");
writeFileSync(exportFile, execFileSync(gatewayBin, ["export", "--config", gwCfg], { env: gwEnv }));
const identity = JSON.parse(execFileSync(gatewayBin, ["identity", "--config", gwCfg], { env: gwEnv, encoding: "utf8" }));
const keysFile = join(work, "keys.json");
writeFileSync(keysFile, JSON.stringify({ v: 2, sensors: { [identity.sensor]: [{ key: identity.public_key, from_seq: 0, until_seq: null }] } }));

function verify(label, cmd, cmdArgs) {
  try {
    console.log(execFileSync(cmd, cmdArgs, { encoding: "utf8" }).trim());
    check(true, `${label}: intact`);
  } catch (e) {
    console.log(String(e.stdout ?? "").trim(), String(e.stderr ?? "").trim());
    check(false, `${label}: intact (exit ${e.status})`);
  }
}
verify("undenia-verify", verifyBin, [exportFile, "--keys", keysFile]);
verify("undenia-verify-py", "uv", ["run", "--quiet", "--project", join(repo, "sdks", "python"), "undenia-verify-py", exportFile, "--keys", keysFile]);
verify("undenia-verify-js", process.execPath, [join(repo, "sdks", "typescript", "dist", "cli.js"), exportFile, "--keys", keysFile]);

const raw = readFileSync(exportFile, "utf8");
const secrets = {
  prompt: PROMPT,
  answer: ANSWER_TEXT,
  "command argument": "ARG-MARK-7391",
  "command output": SHELL_OUT,
  "failing command": "FAIL-ARG-MARK-1188",
  "file name": FILE_NAME,
  "file content": FILE_CONTENT,
  "missing file name": MISSING_FILE,
  "MCP argument": MCP_ARG,
  "MCP result": MCP_RESULT,
  "work directory": work,
  "provider key": PROVIDER_KEY,
  "gateway token": token,
};
// Only a count is printed: the values include test secrets (the gateway token among them).
const leaks = Object.entries(secrets).filter(([, v]) => raw.includes(v)).map(([k]) => k);
check(leaks.length === 0, `export holds none of the ${Object.keys(secrets).length} prompt, argument, output, file, path, key and token values${leaks.length ? ` (leaked: ${leaks.join(", ")})` : ""}`);

const events = raw
  .split("\n")
  .filter(Boolean)
  .map((l) => JSON.parse(l))
  .filter((e) => typeof e.kind === "string");
const declared = events.filter((e) => e.data?.source === "declared" && e.data?.via?.name === "cline");
check(declared.length > 0, `${declared.length} events declared by the hooks`);
check(declared.every((e) => e.agent.id === AGENT), "declared events attributed to the gateway token's agent");
check(declared.every((e) => e.data.server === "cline:local"), "declared events use server cline:local");
check(declared.every((e) => typeof e.data.via.version === "string" && e.data.via.version !== "unknown"), "via.version is set");
check(declared.every((e) => typeof e.data.task_id === "string" && e.data.task_id.length > 0), "declared events carry Cline's task id");
const of = (agent) => declared.filter((e) => e.data.declared_agent_id === agent);

// 1. post mode
// Some 3.x releases do not wait for PostToolUse hooks, so events may reach the gateway out of order:
// they are compared in Cline's order (iteration), which the legacy core does not give (it awaits each hook).
const byIteration = (a, b) => (a.data?.iteration ?? a.iteration ?? 0) - (b.data?.iteration ?? b.iteration ?? 0);
const p = of("cline-post");
const calls = p.filter((e) => e.kind === "mcp.call").sort(byIteration);
const results = p.filter((e) => e.kind === "mcp.result").sort(byIteration);
// Recent 3.x releases end a task with the submit_and_exit tool; the legacy core's attempt_completion runs no hook.
const submits = !legacy && provider.seen.some((s) => s.tools.includes("submit_and_exit"));
const expectedTools = legacy
  ? ["execute_command", "execute_command", "write_to_file", "read_file"]
  : ["run_commands", "run_commands", "editor", "read_files", ...(submits ? ["submit_and_exit"] : [])];
check(
  JSON.stringify(calls.map((e) => e.data.tool)) === JSON.stringify(expectedTools),
  `[post] built-in tools declared in order: ${calls.map((e) => e.data.tool).join(", ")}`,
);
check(results.length === calls.length, "[post] one result per call");
check(JSON.stringify(calls.map((e) => e.data.call_id)) === JSON.stringify(results.map((e) => e.data.call_id)), "[post] each call has its result");
if (legacy) check(calls.every((e) => e.data.call_id_derived === true), "[post] call ids derived (legacy payloads have none)");
else check(calls.map((e) => e.data.call_id).join() === `call_0,call_1,call_2,call_3${submits ? ",call_5" : ""}`, "[post] call ids are the model's");
check(results[1].data.status === "error" && results[1].data.exit_code === 3, "[post] the failing command is declared as an error, exit code 3");
check(results[0].data.status === "ok" && results[0].data.exit_code === 0, "[post] the successful command, exit code 0");
check(results[3].data.status === "error", "[post] the missing file read is declared as an error");
check(!declared.some((e) => e.data.mcp_server === "records"), "[post] the gateway-routed MCP server is not declared twice");
const observedMcp = events.filter((e) => e.kind === "mcp.call" && e.data?.source !== "declared" && e.data?.server === "records");
check(observedMcp.length === 1, "[post] the gateway observed the MCP call");
const observedResult = events.find((e) => e.kind === "mcp.result" && e.data?.source !== "declared" && e.data?.server === "records");
check(observedResult?.agent.id === AGENT, "[post] the MCP call is attributed to the token's agent");
const posts = captured.post.filter((x) => ["PostToolUse", "tool_result"].includes(x.hookName));
const builtins = [...posts].sort(byIteration).filter((x) => !(x.tool_result?.name ?? x.postToolUse?.toolName ?? "").startsWith("records") && (x.postToolUse?.toolName ?? "") !== "use_mcp_tool");
check(builtins.length === calls.length, "[post] as many captured post payloads as declared calls");
builtins.forEach((payload, i) => {
  const args0 = payload.tool_result ? payload.tool_result.input : payload.postToolUse.parameters;
  const result0 = payload.tool_result ? payload.tool_result.output : payload.postToolUse.result;
  check(calls[i].data.args_sha256 === contentSha256(args0), `[post] args_sha256 of ${calls[i].data.tool} matches what Cline passed`);
  check(results[i].data.result_sha256 === contentSha256(result0 ?? ""), `[post] result_sha256 of ${calls[i].data.tool} matches what Cline passed`);
});

// 2. pre-and-post
const prAll = of("cline-pre");
const pr = prAll.filter((e) => e.data.call_id === prAll[0]?.data.call_id);
check(prAll.length === (submits ? 4 : 2) && pr.map((e) => e.kind).join() === "mcp.call,mcp.result", "[pre] each tool: call, then result");
check(pr[0].data.declared_before_call === true, "[pre] the call is declared before the tool runs");
check(pr[0].data.call_id === pr[1].data.call_id, "[pre] same call id");
check(pr[0].seq < pr[1].seq, "[pre] chained in order");

// 3-5: nothing declared
check(of("cline-strict").length === 0 && of("cline-down").length === 0 && of("cline-broken").length === 0, "[strict, down, broken] nothing declared");

// Model calls observed by the gateway
const llm = events.filter((e) => e.kind.startsWith("llm.") && e.data?.source !== "declared");
check(llm.length >= 10, `the gateway recorded the model calls it proxied (${llm.length} llm.* events)`);
check(llm.every((e) => e.agent.id === AGENT), "model calls attributed to the token's agent");
check(llm.some((e) => e.kind === "llm.request" && e.data.stream === true), "streamed model calls recorded");
check(llm.some((e) => e.kind === "llm.response" && e.data.status === 500), "the failed model call recorded with the provider's status (500)");

// A hook a Cline release did not wait for may still be finishing: removal is best effort.
if (!args.keep) {
  try {
    rmSync(work, { recursive: true, force: true, maxRetries: 5, retryDelay: 500 });
  } catch {
    console.log(`could not remove ${work} entirely`);
  }
}
console.log("all checks passed");
process.exit(0);
