// SPDX-License-Identifier: Apache-2.0
// Copies the standalone assets that are published next to the bundle.
import { copyFile, mkdir } from 'node:fs/promises';

const files = [
  ['src/tokens/tokens.css', 'dist/tokens.css'],
  ['src/i18n/messages/en.json', 'dist/messages/en.json'],
  ['src/i18n/messages/fr.json', 'dist/messages/fr.json'],
  ['src/i18n/messages/es.json', 'dist/messages/es.json'],
  ['../LICENSE', 'LICENSE'],
  ['../NOTICE', 'NOTICE'],
];

await mkdir('dist/messages', { recursive: true });
for (const [from, to] of files) await copyFile(from, to);
