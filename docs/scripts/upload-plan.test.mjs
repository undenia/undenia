import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { hashSite, isSafePath, parseList, plan, prepare } from './upload-plan.mjs';

const a = 'a'.repeat(64);
const b = 'b'.repeat(64);

test('only new and changed files are uploaded, missing ones are removed', () => {
  const p = plan({ 'same.html': a, 'changed.html': a, 'gone.js': a }, { 'same.html': a, 'changed.html': b, 'new.js': b });
  assert.deepEqual(p.upload, ['changed.html', 'new.js']);
  assert.deepEqual(p.remove, ['gone.js']);
  assert.deepEqual(p.pending, { 'same.html': a, 'changed.html': null, 'gone.js': null, 'new.js': null });
});

test('after an interrupted deployment, every file it may have touched is handled again', () => {
  const old = { 'x.html': a, 'gone.js': a };
  const { pending } = plan(old, { 'x.html': b, 'new.js': b });
  // The next deployment publishes the old content again, without new.js.
  const p = plan(pending, old);
  assert.deepEqual(p.upload, ['gone.js', 'x.html']);
  assert.deepEqual(p.remove, ['new.js']);
});

test('an invalid list means a full upload', () => {
  for (const text of ['', '<html>', '{}', '{"files":{}}', '{"files":[]}', '{"files":{"a":"x"}}', `{"files":{"../a":"${a}"}}`]) {
    assert.equal(parseList(text), null, text);
  }
  assert.deepEqual(parseList(`{"files":{"a.html":"${a}","b":null}}`), { 'a.html': a, b: null });
});

test('file names that could change an lftp command are refused', () => {
  for (const path of ['en/index.html', '.htaccess', '_astro/a.B-1_2.css', 'pagefind/fragment/en_1.pf_fragment']) assert.ok(isSafePath(path), path);
  for (const path of ['a b', 'a"; rm x', 'a\nb', '/a', '../a', 'a//b', '-a', 'a$b', 'a*']) assert.ok(!isSafePath(path), path);
});

test('prepare writes the new list and splits pages from the other files', () => {
  const dir = mkdtempSync(join(tmpdir(), 'upload-plan-'));
  const site = join(dir, 'site');
  mkdirSync(join(site, 'en'), { recursive: true });
  writeFileSync(join(site, 'en/index.html'), 'page');
  writeFileSync(join(site, 'style.css'), 'style');
  assert.deepEqual(prepare(join(dir, 'missing.json'), site, join(dir, 'full')), { mode: 'full', upload: 2, remove: 0 });
  assert.deepEqual(parseList(readFileSync(join(site, '.files.json'), 'utf8')), hashSite(site));

  writeFileSync(join(dir, 'published.json'), JSON.stringify({ files: { ...hashSite(site), 'style.css': b, 'old.css': b } }));
  assert.deepEqual(prepare(join(dir, 'published.json'), site, join(dir, 'out')), { mode: 'incremental', upload: 1, remove: 1 });
  assert.ok(existsSync(join(dir, 'out/first/style.css')));
  assert.ok(!existsSync(join(dir, 'out/pages/en/index.html')));
  assert.equal(readFileSync(join(dir, 'out/remove.lftp'), 'utf8'), 'rm -f "old.css"\n');
});
