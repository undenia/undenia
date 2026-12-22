// Fails when an installed npm package has a license that is not on the allow list.
// Fonts (SIL OFL 1.1) are accepted only for the self-hosted @fontsource packages.
import { execFileSync } from 'node:child_process';

const allowed = new Set([
  'MIT',
  'Apache-2.0',
  'BSD-2-Clause',
  'BSD-3-Clause',
  'ISC',
  '0BSD',
  'BlueOak-1.0.0',
  'CC0-1.0',
  'CC-BY-4.0',
  'Python-2.0',
  'Unicode-3.0',
  'Zlib',
  // Unmodified dependencies only (axe-core, lightningcss).
  'MPL-2.0',
]);

const packages = JSON.parse(execFileSync('npm', ['query', '*'], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));

function ok(p) {
  // The local stub that replaces sharp (tools/no-sharp, MIT) is listed without metadata.
  if (p.location === 'node_modules/sharp' && !p.name) return true;
  if (typeof p.license !== 'string') return false;
  if (p.license === 'OFL-1.1') return p.name.startsWith('@fontsource/');
  return p.license
    .replace(/[()]/g, '')
    .split(/\s+OR\s+/)
    .some((id) => allowed.has(id.trim()));
}

const problems = packages.filter((p) => !p.private && p.name !== 'undenia-docs' && !ok(p));
if (problems.length) {
  console.error(
    `Incompatible or unknown licenses:\n  ${problems.map((p) => `${p.name}@${p.version}: ${JSON.stringify(p.license)}`).join('\n  ')}`,
  );
  process.exit(1);
}
console.log(`Checked ${packages.length} packages: all licenses are allowed.`);
