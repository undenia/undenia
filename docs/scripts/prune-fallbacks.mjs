// The generated reference (CLI, Python, TypeScript) exists in English only.
// Starlight still renders a French and a Spanish copy of every page of it
// (English content with a notice), which triples the number of files to
// upload. This script removes those copies after the build; the .htaccess of
// the version redirects /fr/reference/<generated>/... and /es/... to /en/.
import { rm } from 'node:fs/promises';
import { join } from 'node:path';

export const GENERATED = ['cli', 'python', 'typescript'];

if (import.meta.url === `file://${process.argv[1]}`) {
  const dist = new URL('../dist/', import.meta.url).pathname;
  for (const lang of ['fr', 'es']) {
    for (const dir of GENERATED) {
      await rm(join(dist, lang, 'reference', dir), { recursive: true, force: true });
    }
  }
  console.log('prune-fallbacks: French and Spanish copies of the generated reference removed.');
}
