#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * End-to-end check of the Mastra connector.
 *
 * Starts, on loopback only:
 *
 *     fake OpenAI provider ◀── undenia-gateway ◀── Mastra agents (e2e/app.mjs)
 *                                    ▲                     │
 *                                    └── TLS terminator ◀──┘ declared events (UndeniaExporter)
 *
 * Mastra sends its model calls through `undenia-gateway` (model `url` = the
 * gateway, `apiKey` = the agent's gateway token): the gateway records what
 * really leaves for the provider, signed with its own key. The exporter
 * declares each model call and tool call to the same gateway
 * (`POST /v1/declared`). At the end the gateway journal is exported and
 * checked with `undenia-verify` (Rust), `undenia-verify-py` (Python) and
 * `undenia-verify-js` (TypeScript), and the script asserts that the declared
 * events are there and that no prompt, answer, argument, result or key leaked.
 *
 * Usage (from integrations/mastra, after `cargo build -p undenia-gateway -p undenia-verify`,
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

import { ANSWER_TEXT, startFakeProvider } from "../test/support/fake-provider.mjs";
import { INSTRUCTIONS, PROMPT, TOOL_ERROR, TOOL_RESULT, WORKFLOW_INPUT } from "../test/support/mastra.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const pkgDir = resolve(here, "..");
const repo = resolve(pkgDir, "..", "..");
const PROVIDER_KEY = "provider-key-TEST-0019";
const AGENT = "mastra-dev-1";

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

/** Run the Mastra application; resolves with its JSON summary. */
function runApp(env) {
  return new Promise((res, rej) => {
    const child = spawn(process.execPath, [join(here, "app.mjs")], { env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    let err = "";
    child.stdout.on("data", (c) => (out += c));
    child.stderr.on("data", (c) => (err += c));
    child.on("exit", (code) => {
      if (code !== 0) return rej(new Error(`app exited with ${code}: ${err}`));
      const line = out.trim().split("\n").pop();
      try {
        res({ ...JSON.parse(line), stderr: err });
      } catch {
        rej(new Error(`no summary from the app: ${out} ${err}`));
      }
    });
  });
}

const work = mkdtempSync(join(tmpdir(), "undenia-mastra-e2e-"));
console.log(`work directory: ${work}`);
check(existsSync(join(pkgDir, "dist", "index.js")), "connector is built (pnpm build)");

const provider = await startFakeProvider();
const [gwPort, adminPort, tlsPort] = [await freePort(), await freePort(), await freePort()];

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
const token = execFileSync(gatewayBin, ["token", "--config", gwCfg, "--agent", AGENT, "--name", "Mastra on dev-1", "--ttl", "3600"], {
  encoding: "utf8",
  env: gwEnv,
}).trim();

const gwLog = openSync(join(work, "gateway.log"), "w");
const gateway = spawn(gatewayBin, ["serve", "--config", gwCfg], { env: gwEnv, stdio: ["ignore", gwLog, gwLog] });
await waitPort(gwPort);

const app = await runApp({
  PROVIDER_URL: `http://127.0.0.1:${gwPort}/openai/v1`,
  GATEWAY_TOKEN: token,
  UNDENIA_ENDPOINT: `https://localhost:${tlsPort}`,
  UNDENIA_TOKEN: token,
  UNDENIA_CA_FILE: certFile,
});
console.log(`mastra ${app.mastra}; outcomes ${JSON.stringify(app.outcomes)}`);
const { outcomes, stats } = app;
const withMcp = "mcp" in outcomes;
for (const name of ["generate", "stream", "tool-error", "hidden", ...(withMcp ? ["mcp"] : [])]) {
  check(outcomes[name] === ANSWER_TEXT, `scenario ${name}: the provider's answer came back through the gateway`);
}
check(outcomes.workflow === "success", "scenario workflow: the workflow succeeded");
check(/^error:/.test(outcomes["model-error"]), "scenario model-error: the provider's failure reached the agent");
check(stats.errors === 0 && stats.droppedQueueFull + stats.droppedAfterRetries + stats.rejected === 0, `exporter: no error, nothing dropped (${stats.sent} sent)`);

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

function verify(label, cmd, cmdArgs) {
  try {
    const out = execFileSync(cmd, cmdArgs, { encoding: "utf8" });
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
  instructions: INSTRUCTIONS,
  answer: ANSWER_TEXT,
  "tool argument": "ARG-MARK",
  "tool result": TOOL_RESULT,
  "tool error message": TOOL_ERROR,
  "workflow input": WORKFLOW_INPUT,
  "MCP result": "MCP-RESULT-MARK",
  "name from the content": "carol",
  "provider key": PROVIDER_KEY,
  "gateway token": token,
};
for (const [label, value] of Object.entries(mustNotLeak)) check(!raw.includes(value), `export does not contain the ${label}`);

const events = raw
  .split("\n")
  .filter(Boolean)
  .map((l) => JSON.parse(l))
  .filter((e) => typeof e.kind === "string");
const declared = events.filter((e) => e.data?.source === "declared");
const fromMastra = declared.filter((e) => e.data?.via?.name === "mastra");
check(fromMastra.length > 0 && fromMastra.length === declared.length, `declared events from Mastra (${fromMastra.length})`);
check(fromMastra.every((e) => e.agent.id === AGENT), "declared events attributed to the gateway token's agent");
const claimed = new Set(fromMastra.map((e) => e.data.declared_agent_id));
check(
  ["payroll-agent", "failing-agent", ...(withMcp ? ["notes-agent"] : [])].every((a) => claimed.has(a)),
  `claimed Mastra agents kept as declared_agent_id (${[...claimed].join(", ")})`,
);
check(fromMastra.every((e) => e.data.via.version === app.mastra), "via carries the Mastra version");
const calls = fromMastra.filter((e) => e.kind === "mcp.call");
const results = fromMastra.filter((e) => e.kind === "mcp.result");
check(
  calls.length >= 5 && new Set(calls.map((e) => e.data.call_id)).size === calls.length && calls.every((c) => results.some((r) => r.data.call_id === c.data.call_id)),
  `each declared mcp.call has its mcp.result (${calls.length})`,
);
const requests = fromMastra.filter((e) => e.kind === "llm.request");
const responses = fromMastra.filter((e) => e.kind === "llm.response");
check(requests.length >= 11 && requests.length === responses.length, `one llm.request and one llm.response per model call (${requests.length})`);
check(results.some((e) => e.data.tool === "broken" && typeof e.data.error === "string"), "failed tool declared with error");
check(responses.some((e) => e.data.declared_agent_id === "failing-agent" && typeof e.data.error === "string"), "failed model call declared with error");
check(fromMastra.some((e) => e.data.workflow === "payroll-desk" && e.data.step === "ask-payroll"), "workflow and step kept on the events of the workflow run");
check(fromMastra.some((e) => e.data.content_withheld === true), "content hidden by Mastra declared as withheld");
if (withMcp) check(calls.some((e) => e.data.server === "notes" && e.data.tool === "search_notes"), "MCP tool declared with its server");
const observed = events.filter((e) => e.kind.startsWith("llm.") && e.data?.source !== "declared");
check(observed.length >= 2 * requests.length, `the gateway recorded the model calls it proxied (${observed.length} llm.* events)`);
check(observed.every((e) => e.agent.id === AGENT), "observed model calls attributed to the same agent");

if (!args.keep) rmSync(work, { recursive: true, force: true });
console.log("all checks passed");
process.exit(0);
