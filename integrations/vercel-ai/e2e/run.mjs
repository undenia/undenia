#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * End-to-end check of the Vercel AI SDK connector.
 *
 * Starts, on loopback only:
 *
 *     fake OpenAI provider ◀── undenia-gateway ◀── e2e/app.mjs (AI SDK + @undenia/ai-sdk)
 *                                │      ▲                 │
 *                                │      └─ TLS terminator ◀┘ declared events (POST /v1/declared)
 *                                └── POST /v1/otlp/traces ◀── e2e/otel-app.mjs (AI SDK telemetry, no connector)
 *
 * The application's model calls go through undenia-gateway (provider
 * `baseURL` = the gateway, `apiKey` = the agent's gateway token): the gateway
 * records what really leaves for the provider, signed with its own key. The
 * connector declares each model call and tool execution to the same gateway.
 * A second application uses no connector at all, only the AI SDK's
 * OpenTelemetry integration exporting to the gateway's OTLP receiver.
 * At the end the gateway journal is exported and checked with
 * `undenia-verify` (Rust), `undenia-verify-py` (Python) and
 * `undenia-verify-js` (TypeScript), and the script asserts the declared
 * events, their links, and that no prompt, answer, argument, result or key
 * leaked. It also checks that the application is neither broken nor slowed
 * when Undenia is down.
 *
 * Usage (from integrations/vercel-ai, after `cargo build -p undenia-gateway -p undenia-verify`,
 * `pnpm build` here and in sdks/typescript, and `uv sync` in sdks/python):
 *
 *     node e2e/run.mjs --bin-dir ../../target/debug
 *
 * Exit code 0 when every check passes.
 */
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdtempSync, openSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import tls from "node:tls";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

import { contentHash } from "../dist/index.js";
import { BOOM, PROMPT, RESULT, SYSTEM } from "../test/support/app.mjs";
import { ANSWER_TEXT, startFakeProvider, TOOL_ARG } from "../test/support/fake-provider.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const pkgDir = resolve(here, "..");
const repo = resolve(pkgDir, "..", "..");
const PROVIDER_KEY = "provider-key-TEST-0003";
const AGENT = "invoice-bot";

const { values: args } = parseArgs({ options: { "bin-dir": { type: "string" }, keep: { type: "boolean" } } });
if (!args["bin-dir"]) {
  console.error("usage: node e2e/run.mjs --bin-dir <dir with undenia-gateway and undenia-verify>");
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

/** Run a node script; resolve to { code, stdout, ms }. */
function runNode(script, scriptArgs, env) {
  return new Promise((res) => {
    const started = Date.now();
    const child = spawn(process.execPath, [script, ...scriptArgs], { env: { ...process.env, ...env }, cwd: pkgDir, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (d) => (stdout += d));
    child.stderr.on("data", (d) => (stderr += d));
    child.on("exit", (code) => {
      if (code !== 0) console.log(stdout, stderr);
      res({ code, stdout, ms: Date.now() - started });
    });
  });
}

const work = mkdtempSync(join(tmpdir(), "undenia-ai-sdk-e2e-"));
console.log(`work directory: ${work}`);
check(existsSync(join(pkgDir, "dist", "index.js")), "connector is built (pnpm build)");
const aiVersion = JSON.parse(readFileSync(join(pkgDir, "node_modules", "ai", "package.json"), "utf8")).version;
console.log(`ai ${aiVersion}`);

const provider = await startFakeProvider();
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
    base_url: http://127.0.0.1:${provider.port}
    api_key: { env: FAKE_PROVIDER_KEY }
recording:
  store_bodies: false
  checkpoint_every_secs: 1
sink:
  kind: none
`,
);
const mint = (agent, name) =>
  execFileSync(gatewayBin, ["token", "--config", gwCfg, "--agent", agent, "--name", name, "--ttl", "3600"], { encoding: "utf8", env: gwEnv }).trim();
const token = mint("web-app-1", "Invoice web app");
const otelToken = mint("web-app-otel", "Invoice web app (OpenTelemetry)");

const gwLog = openSync(join(work, "gateway.log"), "w");
const gateway = spawn(gatewayBin, ["serve", "--config", gwCfg], { env: gwEnv, stdio: ["ignore", gwLog, gwLog] });
await waitPort(gwPort);

const gatewayUrl = `http://127.0.0.1:${gwPort}/openai/v1`;
const connectorEnv = { UNDENIA_ENDPOINT: `https://localhost:${tlsPort}`, UNDENIA_TOKEN: token, UNDENIA_CA_FILE: certFile };

// 1. The connector: model calls through the gateway, declared events to it.
const app = await runNode(join(here, "app.mjs"), [gatewayUrl, token, AGENT], connectorEnv);
check(app.code === 0, "application with the connector runs through undenia-gateway");
const appOut = JSON.parse(app.stdout.trim().split("\n").pop());
check(appOut.outcomes.generate.text === ANSWER_TEXT, "the provider's answer came back through the gateway");
check(appOut.outcomes["stream-tool"].text === ANSWER_TEXT, "streamed answer after a tool call");
check(appOut.outcomes["generate-broken"].toolErrors === 1, "the failing tool failed as usual");
check(appOut.outcomes["stream-fail"].error === "AI_APICallError", "the provider error reached the application unchanged");
check(appOut.stats.errors === 0 && appOut.stats.sent === appOut.stats.queued && appOut.stats.sent >= 14, `every declared event was accepted (${appOut.stats.sent})`);

// 2. Undenia down (nothing listens on deadPort): the application still works, without delay.
const down = await runNode(join(here, "app.mjs"), [gatewayUrl, token, "down-bot"], { ...connectorEnv, UNDENIA_ENDPOINT: `https://localhost:${deadPort}` });
check(down.code === 0, "Undenia down: the application still works");
const downOut = JSON.parse(down.stdout.trim().split("\n").pop());
check(downOut.outcomes.generate.text === ANSWER_TEXT && downOut.outcomes["stream-tool"].text === ANSWER_TEXT, "Undenia down: same answers");
check(downOut.stats.droppedAfterRetries > 0, "Undenia down: undelivered events are counted");
console.log(`     run with Undenia up: ${Math.round(appOut.ranMs)} ms, down: ${Math.round(downOut.ranMs)} ms`);
check(downOut.ranMs < appOut.ranMs + 2000, "Undenia down: the application is not slowed");

// 3. The OpenTelemetry path (AI SDK 7 telemetry integrations, no connector).
const otel = {};
if (Number(aiVersion.split(".")[0]) >= 7) {
  for (const mode of ["legacy", "genai"]) {
    const r = await runNode(join(here, "otel-app.mjs"), [mode, gatewayUrl, otelToken], {
      OTEL_EXPORTER_OTLP_TRACES_ENDPOINT: `http://127.0.0.1:${gwPort}/v1/otlp/traces`,
      OTEL_EXPORTER_OTLP_TRACES_HEADERS: `Authorization=Bearer%20${otelToken}`,
    });
    otel[mode] = r.code === 0;
    check(r.code === 0, `OpenTelemetry path (${mode}): application exports its spans to the gateway`);
  }
} else {
  console.log(`skip OpenTelemetry path: it needs AI SDK 7 (@ai-sdk/otel), found ${aiVersion}`);
}

await new Promise((r) => setTimeout(r, 3000)); // gateway checkpoint (1 s)
gateway.kill("SIGTERM");
await new Promise((r) => gateway.on("exit", r));
terminator.close();
await provider.close();

const exportFile = join(work, "export.jsonl");
writeFileSync(exportFile, execFileSync(gatewayBin, ["export", "--config", gwCfg], { env: gwEnv }));
const identity = JSON.parse(execFileSync(gatewayBin, ["identity", "--config", gwCfg], { env: gwEnv, encoding: "utf8" }));
const keysFile = join(work, "keys.json");
writeFileSync(keysFile, JSON.stringify({ v: 2, sensors: { [identity.sensor]: [{ key: identity.public_key, from_seq: 0, until_seq: null }] } }));

function verify(label, cmd, cmdArgs, options = {}) {
  try {
    const out = execFileSync(cmd, cmdArgs, { encoding: "utf8", ...options });
    console.log(out.trim());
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
const mustNotLeak = {
  prompt: PROMPT,
  "prompt marker": "PROMPT-MARK",
  "system prompt": SYSTEM,
  answer: ANSWER_TEXT,
  "answer marker": "ANSWER-MARK",
  "word of the answer": "alice",
  "tool argument": TOOL_ARG,
  "tool result": RESULT,
  "tool error message": BOOM,
  "scenario marker": "SCENARIO:",
  "provider key": PROVIDER_KEY,
  "gateway token": token,
  "OpenTelemetry gateway token": otelToken,
};
for (const [label, value] of Object.entries(mustNotLeak)) check(!raw.includes(value), `export does not contain the ${label}`);

const events = raw
  .split("\n")
  .filter(Boolean)
  .map((l) => JSON.parse(l))
  .filter((e) => typeof e.kind === "string");
const declared = events.filter((e) => e.data?.source === "declared");
const fromConnector = declared.filter((e) => e.data?.via?.name === "ai-sdk");
check(fromConnector.length >= 14, `connector events recorded (${fromConnector.length})`);
check(fromConnector.every((e) => e.agent.id === "web-app-1"), "declared events attributed to the gateway token's agent");
check(fromConnector.every((e) => e.data.declared_agent_id === AGENT), "claimed agent kept as declared_agent_id");
check(fromConnector.every((e) => e.data.via.version === aiVersion), "via carries the AI SDK version");
check(!fromConnector.some((e) => e.data.declared_agent_id === "down-bot"), "nothing was recorded while Undenia was down");
const kinds = (k) => fromConnector.filter((e) => e.kind === k);
check(kinds("llm.request").length === 6 && kinds("llm.response").length === 6, "six model calls declared (request and response)");
check(
  kinds("llm.request").every((r) => kinds("llm.response").some((s) => s.data.request_id === r.data.request_id)),
  "each llm.request has its llm.response",
);
check(kinds("llm.response").some((e) => e.data.stream === true && e.data.finish_reason === "stop" && e.data.tokens_out === 3), "streamed call declared with usage");
check(kinds("llm.response").some((e) => e.data.error === "AI_APICallError" && e.data.status_code === 500), "failed model call declared with its error");
const toolCall = kinds("mcp.call").find((e) => e.data.tool === "lookup");
check(toolCall?.data.server === "ai-sdk:local" && toolCall.data.args_sha256 === contentHash({ query: TOOL_ARG }), "tool call declared with the hash of its input");
check(
  kinds("mcp.result").some((e) => e.data.call_id === toolCall.data.call_id && e.data.result_sha256 === contentHash(`${RESULT} for ${TOOL_ARG}`)),
  "tool result declared with the hash of its output",
);
check(kinds("llm.response").some((e) => (e.data.tool_call_ids ?? []).includes(toolCall.data.call_id)), "the model's tool call id links llm.response to mcp.call");
check(kinds("mcp.result").some((e) => e.data.tool === "broken" && e.data.error === "Error"), "failed tool declared with its error class");

const observed = events.filter((e) => e.kind.startsWith("llm.") && e.data?.source !== "declared");
check(observed.some((e) => e.agent.id === "web-app-1"), `the gateway recorded the model calls it proxied (${observed.length} llm.* events)`);
const answerHash = contentHash([{ type: "text", text: ANSWER_TEXT }]);
check(kinds("llm.response").filter((e) => e.data.body_sha256 === answerHash).length >= 3, "generated and streamed answers hash the same");

if (Object.keys(otel).length) {
  const viaOtel = (mode) => declared.filter((e) => e.agent.id === "web-app-otel" && e.data?.via?.name === `invoice-app-otel-${mode}`);
  for (const mode of Object.keys(otel)) {
    const ev = viaOtel(mode);
    const k = (kind) => ev.filter((e) => e.kind === kind).length;
    check(k("llm.request") >= 2 && k("llm.response") >= 2 && k("mcp.call") >= 1 && k("mcp.result") >= 1, `OpenTelemetry path (${mode}): model and tool calls recorded by the receiver`);
    if (mode === "legacy") check(ev.some((e) => e.data.declared_agent_id === "invoice-bot-otel"), "OpenTelemetry path (legacy): functionId kept as declared_agent_id");
  }
}

if (!args.keep) rmSync(work, { recursive: true, force: true });
console.log("all checks passed");
process.exit(0);
