// SPDX-License-Identifier: Apache-2.0
// Checks the application catalogs: same keys in en, fr and es, the same
// ICU arguments as English, every key used by the code, no unknown key used.
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

const dir = new URL('../src/', import.meta.url).pathname;
const load = (l) => JSON.parse(readFileSync(join(dir, 'messages', `${l}.json`), 'utf8'));
const catalogs = { en: load('en'), fr: load('fr'), es: load('es') };
const errors = [];
const args = (msg) => new Set([...msg.matchAll(/\{\s*([a-zA-Z0-9_]+)/g)].map((m) => m[1]));

for (const [lang, cat] of Object.entries(catalogs)) {
  for (const key of Object.keys(catalogs.en)) {
    if (!(key in cat)) errors.push(`${lang}: missing ${key}`);
    else {
      const a = [...args(catalogs.en[key])].sort().join(',');
      const b = [...args(cat[key])].sort().join(',');
      if (a !== b) errors.push(`${lang}: ${key} uses {${b}} instead of {${a}}`);
    }
  }
  for (const key of Object.keys(cat)) if (!(key in catalogs.en)) errors.push(`${lang}: unknown key ${key}`);
}

const files = [];
const walk = (d) => {
  for (const f of readdirSync(d)) {
    const p = join(d, f);
    if (statSync(p).isDirectory()) walk(p);
    else if (/\.(ts|tsx)$/.test(f)) files.push(p);
  }
};
walk(dir);
const used = new Set();
for (const f of files) for (const m of readFileSync(f, 'utf8').matchAll(/'(app\.[A-Za-z0-9_.]+)'/g)) used.add(m[1]);
for (const k of used) if (!(k in catalogs.en)) errors.push(`code uses unknown key ${k}`);
for (const k of Object.keys(catalogs.en)) if (!used.has(k)) errors.push(`unused key ${k}`);

if (errors.length) {
  for (const e of errors) console.error(e);
  process.exit(1);
}
console.log(`messages ok: ${Object.keys(catalogs.en).length} keys in en, fr, es`);
