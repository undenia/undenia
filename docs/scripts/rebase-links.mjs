// Doc pages link to each other with root-relative paths (/en/..., /fr/..., /es/...),
// written once for every version. After the build, this script prefixes those
// links with the version (/<version>/en/...), in every HTML file of dist/.
import { readdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

export function rebase(html, version) {
  return (
    html
      .replace(/(\shref=")\/(en|fr|es)\//g, `$1/${version}/$2/`)
      // starlight-typedoc writes its pages under en/ and its sidebar links get the
      // locale added a second time (/<version>/fr/en/reference/typescript/...).
      .replaceAll(new RegExp(`(\\shref="/${version.replace(/\./g, '\\.')}/(?:en|fr|es)/)en/reference/typescript/`, 'g'), '$1reference/typescript/')
  );
}

async function* htmlFiles(dir) {
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) yield* htmlFiles(path);
    else if (entry.name.endsWith('.html')) yield path;
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const version = process.env.DOCS_VERSION || 'next';
  const dist = new URL('../dist/', import.meta.url).pathname;
  let changed = 0;
  for await (const file of htmlFiles(dist)) {
    const html = await readFile(file, 'utf8');
    const out = rebase(html, version);
    if (out !== html) {
      changed++;
      await writeFile(file, out);
    }
  }
  console.log(`rebase-links: ${changed} pages updated for ${version}.`);
}
