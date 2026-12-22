// Translation checks of the documentation: every English page exists in French
// and Spanish, with a title, translated prose and links that stay in the same
// language. Pages listed in PENDING exist in English only for now (Starlight
// shows the English page with a notice). Generated reference pages are English only,
// except reference/connectors.md, which gen-connectors.mjs writes in every language.
import assert from 'node:assert/strict';
import { readdir, readFile } from 'node:fs/promises';
import { join, relative } from 'node:path';
import { test } from 'node:test';

const locales = ['en', 'fr', 'es'];
const content = new URL('../src/content/docs/', import.meta.url).pathname;
const GENERATED = /^reference\/(cli\/|python\.md$|typescript\/|connectors\.md$)/;
const PENDING = new Set(['guides/sdks.md']);

async function pages(locale) {
  const base = join(content, locale);
  const files = [];
  const walk = async (dir) => {
    for (const e of await readdir(dir, { withFileTypes: true })) {
      if (e.isDirectory()) await walk(join(dir, e.name));
      else if (/\.mdx?$/.test(e.name)) files.push(relative(base, join(dir, e.name)));
    }
  };
  await walk(base);
  return files.filter((f) => !GENERATED.test(f)).sort();
}

test('every documentation page is translated in every language', async () => {
  const en = await pages('en');
  assert.ok(en.length > 0);
  const title = (t) => /^title:\s*(.+)$/m.exec(t)?.[1];
  const prose = (t) =>
    t
      .replace(/```[\s\S]*?```/g, '')
      .split('\n')
      .filter((line) => line.trim() && !line.startsWith('|'))
      .slice(4, 12)
      .join('\n');
  for (const l of locales.slice(1)) {
    const translated = await pages(l);
    assert.deepEqual(
      translated,
      en.filter((f) => !PENDING.has(f)),
      `pages of ${l} (add the translation, or list the page in PENDING)`,
    );
    for (const file of translated) {
      const original = await readFile(join(content, 'en', file), 'utf8');
      const text = await readFile(join(content, l, file), 'utf8');
      assert.ok(title(text), `${l}/${file} has a title`);
      assert.notEqual(prose(text), prose(original), `${l}/${file} looks untranslated`);
      for (const m of text.matchAll(/\]\((\/[a-z]{2})\//g)) {
        assert.equal(m[1], `/${l}`, `${l}/${file} links to ${m[1]}`);
      }
    }
  }
});
