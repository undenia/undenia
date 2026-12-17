import assert from 'node:assert/strict';
import { test } from 'node:test';
import { addVersion, compareVersions, rootHtaccess } from './versions.mjs';

test('semantic version order, pre-releases before the release', () => {
  const sorted = ['v0.10.0', 'v0.2.0', 'v0.2.0-rc.1', 'v0.2.0-rc.10', 'v0.2.0-rc.2', 'v1.0.0'].sort(compareVersions);
  assert.deepEqual(sorted, ['v0.2.0-rc.1', 'v0.2.0-rc.2', 'v0.2.0-rc.10', 'v0.2.0', 'v0.10.0', 'v1.0.0']);
});

test('first deploy of next: no latest release', () => {
  assert.deepEqual(addVersion(null, 'next'), { latest: null, versions: ['next'] });
});

test('latest is the highest stable release; pre-releases and next are listed', () => {
  let list = addVersion(null, 'next');
  list = addVersion(list, 'v0.1.0-rc.1');
  assert.equal(list.latest, null);
  list = addVersion(list, 'v0.1.0');
  list = addVersion(list, 'v0.2.0-rc.1');
  assert.deepEqual(list, { latest: 'v0.1.0', versions: ['v0.2.0-rc.1', 'v0.1.0', 'v0.1.0-rc.1', 'next'] });
  // Redeploying an older version does not move latest back.
  list = addVersion(list, 'v0.1.0');
  list = addVersion(list, 'v0.2.0');
  assert.equal(list.latest, 'v0.2.0');
});

test('invalid versions are rejected and dropped from the input', () => {
  assert.throws(() => addVersion(null, '../etc'));
  assert.deepEqual(addVersion({ versions: ['next', '<script>'] }, 'v1.0.0').versions, ['v1.0.0', 'next']);
});

test('root rules redirect latest to the stable release, or to next', () => {
  assert.match(rootHtaccess({ latest: 'v0.1.0', versions: [] }), /\^latest\(\/\.\*\)\?\$ \/v0\.1\.0\$1 \[R=302,L\]/);
  assert.match(rootHtaccess({ latest: null, versions: [] }), /\/next\$1 \[R=302,L\]/);
});

test('doc links get the version prefix, typedoc sidebar links lose the extra locale', async () => {
  const { rebase } = await import('./rebase-links.mjs');
  assert.equal(rebase(' href="/fr/security/"', 'v0.1.0'), ' href="/v0.1.0/fr/security/"');
  assert.equal(
    rebase(' href="/v0.1.0/fr/en/reference/typescript/x/"', 'v0.1.0'),
    ' href="/v0.1.0/fr/reference/typescript/x/"',
  );
  assert.equal(rebase(' href="https://x/en/a"', 'next'), ' href="https://x/en/a"');
});
