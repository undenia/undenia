#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * `undenia-cline-hooks`: install, check or remove the Cline hooks, and the
 * `hook` command the hook files run.
 * @module
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { parseArgs } from "node:util";

import { DEFAULT_AGENT_ID, DEFAULT_AGENT_NAME, DEFAULT_TIMEOUT_MS, defaultConfigPath, type HookConfig, loadConfig, parseConfig } from "./config.js";
import { ALLOW, readStdin, runHook } from "./hook.js";
import { check, cliHooksDir, defaultMcpSettings, detectClineVersion, globalHooksDir, install, readMcpServers, uninstall } from "./install.js";
import { MODES, type Mode } from "./mapping.js";
import { VERSION } from "./version.js";

const USAGE = `usage: undenia-cline-hooks <command> [options]

commands:
  install     write the hook files and the configuration
  check       report what would stop tool calls from being recorded, or bypass the gateway
  uninstall   remove the hook files written by install, and the configuration
  hook        (run by Cline) read a hook payload on stdin and declare it
  version     print the version

where the hooks go (install, check, uninstall):
  --hooks-dir DIR       a hooks directory (default: ~/Documents/Cline/Hooks, read by
                        Cline for VS Code and Cline CLI)
  --project DIR         <DIR>/.clinerules/hooks instead (one workspace)
  --config FILE         configuration file (default: ~/.config/undenia/cline-hooks.json)

install:
  --endpoint URL        https://gateway, unix://socket or pipe://name (default:
                        UNDENIA_ENDPOINT at run time, then the local sensor)
  --token-file FILE     gateway token file, mode 600 (default: UNDENIA_TOKEN at run time)
  --agent-id ID         claimed agent id (default: cline)
  --agent-name NAME     claimed agent name (default: Cline)
  --mode MODE           post (default) or pre-and-post
  --strict              stop the task when a tool call cannot be recorded (implies pre-and-post)
  --timeout-ms N        how long one send may take (default: 2000)
  --state-dir DIR       log and counters (default: ~/.local/state/undenia)
  --mcp-settings FILE   cline_mcp_settings.json to read (repeatable; default: the ones found)
  --record-routed       also declare calls to MCP servers already routed through the gateway
  --cline BIN           Cline CLI to ask for its version (default: cline on PATH)
  --cline-version V     the Cline version, when it cannot be detected
  --force               replace hook files that were not written by this package
  --dry-run             print what would be written

check:
  --gateway URL         the gateway's address seen by Cline (checks the MCP servers and,
                        for Cline CLI, the provider)
  --providers FILE      Cline CLI providers.json (default: ~/.cline/data/settings/providers.json)
  --mcp-settings FILE   as above

uninstall:
  --keep-config         keep the configuration file
`;

const OPTIONS = {
  "hooks-dir": { type: "string" },
  project: { type: "string" },
  config: { type: "string" },
  endpoint: { type: "string" },
  "token-file": { type: "string" },
  "agent-id": { type: "string" },
  "agent-name": { type: "string" },
  mode: { type: "string" },
  strict: { type: "boolean" },
  "timeout-ms": { type: "string" },
  "state-dir": { type: "string" },
  "mcp-settings": { type: "string", multiple: true },
  "record-routed": { type: "boolean" },
  cline: { type: "string" },
  "cline-version": { type: "string" },
  force: { type: "boolean" },
  "dry-run": { type: "boolean" },
  gateway: { type: "string" },
  providers: { type: "string" },
  "keep-config": { type: "boolean" },
  "input-file": { type: "string" },
  help: { type: "boolean", short: "h" },
} as const;

export interface Io {
  out: (text: string) => void;
  err: (text: string) => void;
  env: Record<string, string | undefined>;
  platform: NodeJS.Platform;
  stdin: () => Promise<Buffer | null>;
}

const defaultIo: Io = {
  out: (t) => process.stdout.write(`${t}\n`),
  err: (t) => process.stderr.write(`${t}\n`),
  env: process.env,
  platform: process.platform,
  stdin: () => readStdin(process.stdin),
};

function hooksDirOf(values: { "hooks-dir"?: string | undefined; project?: string | undefined }, env: Io["env"], platform: NodeJS.Platform): string {
  if (values["hooks-dir"]) return resolve(values["hooks-dir"]);
  if (values.project) return resolve(values.project, ".clinerules", "hooks");
  return globalHooksDir(env, platform);
}

/** Run the CLI; returns the exit code. */
export async function main(argv: string[], io: Io = defaultIo): Promise<number> {
  const [command, ...rest] = argv;
  if (command === "hook") return hookCommand(rest, io);
  if (!command || command === "--help" || command === "-h" || command === "help") {
    io.out(USAGE);
    return command ? 0 : 2;
  }
  if (command === "version" || command === "--version") {
    io.out(VERSION);
    return 0;
  }
  let values: ReturnType<typeof parseArgs<{ options: typeof OPTIONS; allowPositionals: false }>>["values"];
  try {
    values = parseArgs({ args: rest, options: OPTIONS, allowPositionals: false }).values;
  } catch (e) {
    io.err(`error: ${(e as Error).message}`);
    return 2;
  }
  if (values.help) {
    io.out(USAGE);
    return 0;
  }
  const configPath = resolve(values.config ?? defaultConfigPath(io.env, io.platform));
  let hooksDir = hooksDirOf(values, io.env, io.platform);
  if (command !== "install" && !values["hooks-dir"] && !values.project) {
    // check and uninstall look where install wrote the hooks.
    try {
      hooksDir = loadConfig(configPath).hooksDir ?? hooksDir;
    } catch {
      // no configuration: the default directory
    }
  }
  try {
    switch (command) {
      case "install":
        return installCommand(values, hooksDir, configPath, io);
      case "check":
        return checkCommand(values, hooksDir, configPath, io);
      case "uninstall": {
        const removed = uninstall({ hooksDir, configPath, platform: io.platform, keepConfig: values["keep-config"] === true, dryRun: values["dry-run"] === true });
        for (const p of removed) io.out(`removed ${p}`);
        if (removed.length === 0) io.out("nothing to remove");
        return 0;
      }
      default:
        io.err(`error: unknown command ${command}\n\n${USAGE}`);
        return 2;
    }
  } catch (e) {
    io.err(`error: ${(e as Error).message}`);
    return 1;
  }
}

type Values = Partial<Record<keyof typeof OPTIONS, string | boolean | string[] | undefined>>;

function installCommand(values: Values, hooksDir: string, configPath: string, io: Io): number {
  const mode = (values.mode as string | undefined) ?? "post";
  if (!(MODES as readonly string[]).includes(mode)) {
    io.err(`error: --mode must be one of ${MODES.join(", ")}`);
    return 2;
  }
  const timeout = values["timeout-ms"] === undefined ? DEFAULT_TIMEOUT_MS : Number(values["timeout-ms"]);
  const mcpFiles = (values["mcp-settings"] as string[] | undefined) ?? defaultMcpSettings(io.env, io.platform);
  const skipServers: string[] = [];
  if (values["record-routed"] !== true) {
    for (const file of mcpFiles) {
      for (const server of readMcpServers(file)) if (server.routed) skipServers.push(server.name);
    }
  }
  const clineVersion = (values["cline-version"] as string | undefined) ?? detectClineVersion((values.cline as string | undefined) ?? "cline");
  // parseConfig validates every value the same way the hook will.
  const config: HookConfig = parseConfig({
    endpoint: values.endpoint,
    agent_id: values["agent-id"] ?? DEFAULT_AGENT_ID,
    agent_name: values["agent-name"] ?? DEFAULT_AGENT_NAME,
    mode: values.strict === true ? "pre-and-post" : (mode as Mode),
    strict: values.strict === true,
    skip_servers: skipServers,
    cline_version: clineVersion,
    timeout_ms: timeout,
    token_file: values["token-file"] ? resolve(values["token-file"] as string) : undefined,
    state_dir: values["state-dir"] ? resolve(values["state-dir"] as string) : undefined,
    hooks_dir: hooksDir,
  });
  const result = install({
    hooksDir,
    configPath,
    config,
    platform: io.platform,
    version: VERSION,
    force: values.force === true,
    dryRun: values["dry-run"] === true,
  });
  const verb = values["dry-run"] === true ? "would write" : "wrote";
  io.out(`${verb} ${result.config}`);
  for (const p of result.written) io.out(`${verb} ${p}`);
  for (const p of result.removed) io.out(`${values["dry-run"] === true ? "would remove" : "removed"} ${p}`);
  if (skipServers.length) io.out(`MCP servers routed through the gateway, not declared again: ${skipServers.join(", ")}`);
  if (!values["hooks-dir"] && !values.project && resolve(hooksDir) !== resolve(cliHooksDir(io.env))) {
    io.out(
      `note: Cline for VS Code reads ${hooksDir} (your Documents folder); Cline CLI 3.x reads ${cliHooksDir(io.env)} and ~/.cline/hooks. ` +
        "For Cline CLI, also run install with --hooks-dir ~/.cline/hooks.",
    );
  }
  io.out(`Cline ${clineVersion ?? "version unknown"}; mode ${config.mode}${config.strict ? " (strict)" : ""}; agent ${config.agentId}`);
  return 0;
}

function checkCommand(values: Values, hooksDir: string, configPath: string, io: Io): number {
  const home = io.env.HOME ?? io.env.USERPROFILE ?? "";
  const providers = (values.providers as string | undefined) ?? resolve(io.env.CLINE_DATA_DIR?.trim() || resolve(io.env.CLINE_DIR?.trim() || resolve(home, ".cline"), "data"), "settings", "providers.json");
  let providersFile: string | undefined = providers;
  try {
    readFileSync(providers);
  } catch {
    providersFile = undefined;
  }
  const report = check({
    hooksDir,
    configPath,
    env: io.env,
    platform: io.platform,
    ...(values.project ? { project: values.project as string } : {}),
    mcpSettings: (values["mcp-settings"] as string[] | undefined) ?? defaultMcpSettings(io.env, io.platform),
    ...(providersFile ? { providers: providersFile } : {}),
    ...(values.gateway ? { gateway: values.gateway as string } : {}),
  });
  for (const n of report.notes) io.out(`ok      ${n}`);
  for (const p of report.problems) io.out(`problem ${p}`);
  io.out(report.ok ? "all checks passed" : `${report.problems.length} problem(s)`);
  return report.ok ? 0 : 1;
}

async function hookCommand(argv: string[], io: Io): Promise<number> {
  let output: string;
  // The SDK's retry timers do not hold the event loop: keep it alive until the work is done.
  const keepAlive = setInterval(() => undefined, 1000);
  try {
    const { values } = parseArgs({ args: argv, options: { config: { type: "string" }, "input-file": { type: "string" } }, strict: false });
    const configPath = typeof values.config === "string" ? values.config : undefined;
    const input = typeof values["input-file"] === "string" ? readFileSync(values["input-file"]) : await io.stdin();
    const outcome = await runHook({ input, configPath, env: io.env });
    output = outcome.output;
  } catch {
    output = ALLOW;
  } finally {
    clearInterval(keepAlive);
  }
  io.out(output);
  return 0;
}

/* c8 ignore start */
const invoked = process.argv[1] ? resolve(process.argv[1]) : "";
if (invoked.endsWith("cli.js") || invoked.endsWith("undenia-cline-hooks")) {
  main(process.argv.slice(2)).then(
    (code) => {
      process.exitCode = code;
      // A hook must not outlive its work: Cline waits for it.
      if (process.argv[2] === "hook") setTimeout(() => process.exit(code), 200).unref();
    },
    () => {
      process.stdout.write(`${ALLOW}\n`);
      process.exitCode = 0;
    },
  );
}
/* c8 ignore stop */
