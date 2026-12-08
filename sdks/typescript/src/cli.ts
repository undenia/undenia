#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * `undenia-verify-js`: verify an Undenia export offline. Same interface and
 * exit codes as the reference `undenia-verify`: 0 intact, 1 incomplete,
 * 2 tampered, 3 input error.
 * @module
 */
import { readLines, readTrustedKeys, verifyFile } from "./node.js";
import { b64urlDecode, isUuidV7 } from "./encoding.js";
import { DEFAULT_MAX_FINDINGS, describe, isEmpty, type KeyValidity, type Report, Status, verifyItems } from "./verify.js";
import { VERSION } from "./version.js";

const PROG = "undenia-verify-js";
const USAGE = `usage: ${PROG} <EXPORT> [--keys <KEYS_JSON>] [--key SENSOR=KEY]... [--json] [--max-findings <N>]
Verify an Undenia evidence export (JSON Lines) without trusting anyone.
EXPORT is a .jsonl file, or - for standard input.
Exit codes: 0 intact, 1 incomplete, 2 tampered, 3 input error.`;

export async function main(argv: string[]): Promise<number> {
  const fail = (message: string): number => {
    process.stderr.write(`${PROG}: error: ${message}\n`);
    return Status.ERROR;
  };
  let json = false;
  let maxFindings = DEFAULT_MAX_FINDINGS;
  let keysPath: string | undefined;
  const extra: [string, string][] = [];
  let path: string | undefined;
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    if (arg === "--json") json = true;
    else if (arg === "--version") {
      process.stdout.write(`${PROG} ${VERSION}\n`);
      return 0;
    } else if (arg === "--help" || arg === "-h") {
      process.stdout.write(`${USAGE}\n`);
      return 0;
    } else if (arg === "--keys") {
      keysPath = argv[++i];
      if (keysPath === undefined) return fail("--keys needs a file");
    } else if (arg === "--key") {
      const spec = argv[++i] ?? "";
      const at = spec.indexOf("=");
      const sensor = spec.slice(0, Math.max(at, 0));
      const key = spec.slice(at + 1);
      if (at < 0 || !isUuidV7(sensor)) return fail("--key expects SENSOR_UUID=BASE64URL_PUBLIC_KEY");
      try {
        b64urlDecode(key, 32);
      } catch {
        return fail("--key: the key is not base64url of 32 bytes");
      }
      extra.push([sensor, key]);
    } else if (arg === "--max-findings") {
      maxFindings = Number(argv[++i]);
      if (!Number.isSafeInteger(maxFindings) || maxFindings < 0) return fail("--max-findings must be an integer >= 0");
    } else if (path === undefined && (arg === "-" || !arg.startsWith("-"))) path = arg;
    else return fail(`unexpected argument ${arg}\n${USAGE}`);
  }
  if (path === undefined) return fail(`missing EXPORT\n${USAGE}`);
  let trustedKeys: Record<string, (string | KeyValidity)[]> | undefined;
  try {
    if (keysPath !== undefined) trustedKeys = readTrustedKeys(keysPath);
  } catch (e) {
    const code = (e as NodeJS.ErrnoException).code;
    return fail(code ? `cannot read keys file: ${code}` : `invalid keys: ${(e as Error).message}`);
  }
  for (const [sensor, key] of extra) (trustedKeys ??= {})[sensor] = [...(trustedKeys[sensor] ?? []), key];
  const options = { maxFindings, ...(trustedKeys ? { trustedKeys } : {}) };
  const report: Report = path === "-" ? await verifyItems(readLines("/dev/stdin"), options) : await verifyFile(path, options);
  if (report.status === Status.ERROR) return fail(report.error ?? "input error");
  if (isEmpty(report)) return fail("the export contains no events or checkpoints");
  process.stdout.write(json ? `${JSON.stringify(report, null, 2)}\n` : `${describe(report)}\n`);
  return report.status;
}

const invoked = process.argv[1];
if (invoked !== undefined && /undenia-verify-js$|cli\.[cm]?js$/.test(invoked)) {
  main(process.argv.slice(2)).then(
    (code) => {
      process.exitCode = code;
    },
    () => {
      process.exitCode = Status.ERROR;
    },
  );
}
