// SPDX-License-Identifier: Apache-2.0
// Prepares the upload of a site to a slow FTPS server (one TLS connection per
// file): only the files that changed since the published version are sent.
//
// The published version holds a list of its files with their SHA-256
// (.files.json). Before anything is replaced, a pending list, without the
// hashes of the files about to change, is published: a deployment stopped
// half-way is completed by the next one, whatever it publishes.
//
// Usage: node upload-plan.mjs <published .files.json> <site> <output>
//   Writes <site>/.files.json, and in <output>:
//     mode            "full" (nothing usable is published) or "incremental"
//     pending.json    list to publish first
//     first/, pages/  files to upload: everything but the pages, then the pages
//     remove.lftp     commands deleting the files that no longer exist
import { createHash } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

export const LIST = '.files.json';
const HASH = /^[0-9a-f]{64}$/;

/** A relative path that is safe in an lftp command: no traversal, quote or control character. */
export function isSafePath(path) {
  return /^[^\\"'`$|&;<>*?[\]\s\p{Cc}]+$/u.test(path) && !path.startsWith('/') && !path.startsWith('-')
    && path.split('/').every((part) => part !== '' && part !== '.' && part !== '..');
}

/** Parses a published list; null when absent or invalid. */
export function parseList(text) {
  let files;
  try {
    files = JSON.parse(text)?.files;
  } catch {
    return null;
  }
  if (!files || typeof files !== 'object' || Array.isArray(files)) return null;
  const entries = Object.entries(files);
  if (entries.length === 0) return null;
  if (!entries.every(([path, hash]) => isSafePath(path) && (hash === null || (typeof hash === 'string' && HASH.test(hash))))) {
    return null;
  }
  return Object.fromEntries(entries);
}

/** Compares the published list with the new one. */
export function plan(published, next) {
  const upload = Object.keys(next).filter((path) => published[path] !== next[path]).sort();
  const remove = Object.keys(published).filter((path) => !Object.hasOwn(next, path)).sort();
  // A null hash means "may be there, content unknown".
  const pending = { ...published };
  for (const path of [...upload, ...remove]) pending[path] = null;
  return { upload, remove, pending };
}

export function hashSite(site) {
  const files = {};
  for (const entry of readdirSync(site, { recursive: true, withFileTypes: true })) {
    if (!entry.isFile()) continue;
    const file = join(entry.parentPath, entry.name);
    const path = relative(site, file).split(sep).join('/');
    if (path === LIST) continue;
    if (!isSafePath(path)) throw new Error(`Unsupported file name: ${path}`);
    files[path] = createHash('sha256').update(readFileSync(file)).digest('hex');
  }
  return files;
}

const json = (files) => `${JSON.stringify({ files })}\n`;

export function prepare(publishedFile, site, out) {
  const next = hashSite(site);
  writeFileSync(join(site, LIST), json(next));
  mkdirSync(out, { recursive: true });
  const published = existsSync(publishedFile) ? parseList(readFileSync(publishedFile, 'utf8')) : null;
  writeFileSync(join(out, 'mode'), published ? 'incremental' : 'full');
  if (!published) return { mode: 'full', upload: Object.keys(next).length, remove: 0 };
  const { upload, remove, pending } = plan(published, next);
  writeFileSync(join(out, 'pending.json'), json(pending));
  // A page is only visible once the scripts and styles it names are there.
  for (const dir of ['first', 'pages']) mkdirSync(join(out, dir), { recursive: true });
  for (const path of upload) {
    const target = join(out, path.endsWith('.html') ? 'pages' : 'first', path);
    mkdirSync(dirname(target), { recursive: true });
    cpSync(join(site, path), target);
  }
  writeFileSync(join(out, 'remove.lftp'), remove.map((path) => `rm -f "${path}"\n`).join(''));
  return { mode: 'incremental', upload: upload.length, remove: remove.length };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [published, site, out] = process.argv.slice(2);
  if (!out) {
    console.error('usage: upload-plan.mjs <published .files.json> <site> <output>');
    process.exit(2);
  }
  const { mode, upload, remove } = prepare(published, site, out);
  console.log(`${mode}: ${upload} file(s) to upload, ${remove} to remove`);
}
