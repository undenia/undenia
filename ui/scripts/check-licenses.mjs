// SPDX-License-Identifier: Apache-2.0
// Fails when an installed npm package has a license that is not compatible
// with Apache-2.0. Runtime dependencies get a stricter list than build tools.
// Usage (from the repository root or ui/): node ui/scripts/check-licenses.mjs
import { execFileSync } from 'node:child_process';

const runtime = new Set(['MIT', 'Apache-2.0', 'BSD-2-Clause', 'BSD-3-Clause', 'ISC', '0BSD', 'Unicode-3.0', 'Zlib']);
// Development-only tools that are never shipped in the package. MPL-2.0 is
// accepted for unmodified dependencies; CC-BY-4.0 and CC0-1.0 cover data files.
const devOnly = new Set([...runtime, 'BlueOak-1.0.0', 'MPL-2.0', 'CC-BY-4.0', 'CC0-1.0', 'Python-2.0']);

const packages = JSON.parse(
  execFileSync('npm', ['query', '*'], {
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
    shell: process.platform === 'win32',
  }),
);

/** Accepts an SPDX expression made only of allowed identifiers joined by OR. */
function allowed(license, set) {
  if (typeof license !== 'string' || !license) return false;
  const ids = license.replace(/[()]/g, '').split(/\s+OR\s+/);
  return ids.some((id) => set.has(id.trim()));
}

const problems = [];
for (const p of packages) {
  if (p.private || p.name === '@undenia/ui') continue;
  const set = p.dev ? devOnly : runtime;
  if (!allowed(p.license, set)) {
    problems.push(`${p.name}@${p.version}: ${JSON.stringify(p.license)}${p.dev ? ' (dev)' : ''}`);
  }
}

if (problems.length) {
  console.error(`Incompatible or unknown licenses:\n  ${problems.join('\n  ')}`);
  process.exit(1);
}
console.log(`Checked ${packages.length} packages: all licenses are compatible.`);
