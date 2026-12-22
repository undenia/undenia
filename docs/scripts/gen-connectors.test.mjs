// Tests of the connector compatibility page generator (gen-connectors.mjs).
// No network: the GitHub API is a local HTTP server, or an unreachable address.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { test } from 'node:test';

import {
  anchor,
  fetchStatus,
  loadManifests,
  loadStatus,
  LOCALES,
  pnpmLockVersion,
  pyprojectRange,
  renderPage,
  uvLockVersion,
} from './gen-connectors.mjs';

test('reads a version from uv.lock', () => {
  const lock = 'version = 1\n\n[[package]]\nname = "LiteLLM"\nversion = "1.2.3"\nsource = { registry = "x" }\n\n[[package]]\nname = "openai"\nversion = "2.0.0"\n';
  assert.equal(uvLockVersion(lock, 'litellm'), '1.2.3');
  assert.equal(uvLockVersion(lock, 'openai'), '2.0.0');
  assert.equal(uvLockVersion(lock, 'missing'), null);
});

test('reads a direct dependency of the root importer from pnpm-lock.yaml', () => {
  const lock = [
    "lockfileVersion: '9.0'",
    '',
    'importers:',
    '',
    '  .:',
    '    dependencies:',
    '      zod:',
    '        specifier: ^4.0.0',
    '        version: 4.6.7',
    '    devDependencies:',
    "      '@langchain/core':",
    '        specifier: ^1.5.6',
    '        version: 1.5.6(openai@7.80.0(zod@4.6.7))',
    '',
    '  other:',
    '    dependencies:',
    '      left-pad:',
    '        specifier: 1.0.0',
    '        version: 1.0.0',
    '',
    'packages:',
    '',
  ].join('\n');
  assert.equal(pnpmLockVersion(lock, '@langchain/core'), '1.5.6');
  assert.equal(pnpmLockVersion(lock, 'zod'), '4.6.7');
  assert.equal(pnpmLockVersion(lock, 'left-pad'), null);
});

test('reads a requirement from pyproject.toml, on one line or several', () => {
  const one = '[project]\nname = "x"\n# comment\ndependencies = ["undenia>=0.1.0", "litellm>=1.100,!=1.107.0,<2"]\n\n[project.urls]\n';
  assert.equal(pyprojectRange(one, 'litellm'), '>=1.100,!=1.107.0,<2');
  const several = '[project]\ndependencies = [\n  "undenia>=0.1.0",\n  # "litellm>=0.1",\n  "Langchain_Core >= 1.0, < 2",\n]\n[tool.uv]\ndependencies = ["litellm>=9"]\n';
  assert.equal(pyprojectRange(several, 'langchain-core'), '>=1.0,<2');
  assert.equal(pyprojectRange(several, 'litellm'), null);
});

test('every manifest of the repository resolves its versions', async () => {
  const manifests = await loadManifests();
  assert.ok(manifests.length >= 10);
  for (const m of manifests) {
    for (const tool of m.tools) {
      if (tool.locked) assert.ok(tool.lockedVersion, `${m.key}: locked version of ${tool.package}`);
      if (tool.supported) assert.ok(tool.supportedRange, `${m.key}: supported range of ${tool.package}`);
    }
  }
});

test('the page lists every connector, in every language, without status (offline)', async () => {
  const manifests = await loadManifests();
  for (const lang of LOCALES) {
    const page = renderPage(lang, manifests, null);
    assert.match(page, /^---\ntitle: .+\n/);
    for (const m of manifests) {
      assert.ok(page.includes(`\n### ${m.title}\n`) && page.includes(`](#${anchor(m.title)})`), `${lang}: anchor of ${m.key}`);
      assert.ok(page.includes(`](/${lang}/guides/${m.guide}/)`), `${lang}: guide link of ${m.key}`);
      for (const tool of m.tools) {
        if (tool.lowest) assert.ok(page.includes(tool.lowest), `${lang}: lowest ${tool.package}`);
      }
    }
    for (const other of LOCALES.filter((l) => l !== lang)) assert.ok(!page.includes(`](/${other}/`));
  }
});

test('the page shows the canary result and the release', async () => {
  const manifests = await loadManifests();
  const litellm = manifests.find((m) => m.key === 'litellm');
  const status = {
    fetched_at: '2026-12-21T08:00:00Z',
    repo: 'undenia/undenia',
    workflows: { 'integrations-litellm.yml': { conclusion: 'failure', url: 'https://example.test/run/1', date: '2026-12-21T05:17:00Z' } },
    releases: { 'integration-litellm-v': { tag: 'integration-litellm-v0.2.0', url: 'https://example.test/rel', date: null } },
  };
  const page = renderPage('en', [litellm], status);
  assert.ok(page.includes('[✗ failed](https://example.test/run/1) (2026-12-21)'));
  assert.ok(page.includes('[v0.2.0](https://example.test/rel)'));
  assert.ok(page.includes('as of 2026-12-21'));
});

test('fetches the status from the GitHub API', async () => {
  const manifests = (await loadManifests()).filter((m) => ['litellm', 'hermes', 'goose'].includes(m.key));
  const seen = [];
  const server = createServer((req, res) => {
    seen.push(req.url);
    res.setHeader('content-type', 'application/json');
    if (req.url.startsWith('/repos/o/r/releases')) {
      res.end(JSON.stringify([
        { tag_name: 'integration-litellm-v0.9.0', draft: false, html_url: 'u9', published_at: 'd9' },
        { tag_name: 'integration-litellm-v0.10.0', draft: false, html_url: 'u10', published_at: 'd10' },
        { tag_name: 'integration-litellm-v0.11.0', draft: true, html_url: 'u11', published_at: 'd11' },
      ]));
    } else if (req.url === '/repos/o/r/git/matching-refs/tags/integration-') {
      res.end(JSON.stringify([{ ref: 'refs/tags/integration-hermes-v0.1.0' }, { ref: 'refs/tags/integration-litellm-v0.1.0' }]));
    } else if (req.url.startsWith('/repos/o/r/actions/workflows?')) {
      res.end(JSON.stringify({ workflows: [
        { id: 11, path: '.github/workflows/integrations-litellm.yml' },
        { id: 12, path: '.github/workflows/integrations-hermes.yml' },
      ] }));
    } else if (req.url.startsWith('/repos/o/r/actions/workflows/11/runs')) {
      res.end(JSON.stringify({ workflow_runs: [{ conclusion: 'success', html_url: 'run', created_at: '2026-12-21T05:17:00Z' }] }));
    } else {
      res.end(JSON.stringify({ workflow_runs: [] }));
    }
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  try {
    const api = `http://127.0.0.1:${server.address().port}`;
    const status = await fetchStatus(manifests, { api, repo: 'o/r' });
    assert.deepEqual(status.workflows['integrations-litellm.yml'], { conclusion: 'success', url: 'run', date: '2026-12-21T05:17:00Z' });
    assert.equal(status.workflows['integrations-goose.yml'], null);
    assert.equal(status.releases['integration-litellm-v'].tag, 'integration-litellm-v0.10.0');
    assert.equal(status.releases['integration-hermes-v'].tag, 'integration-hermes-v0.1.0');
    assert.ok(seen.every((u) => u.startsWith('/repos/o/r/')));
    // Manifest values never reach a request URL.
    assert.ok(!seen.some((u) => u.includes('.yml') || u.includes('hermes')));
  } finally {
    server.close();
  }
});

test('an unreachable API leaves the status out instead of failing the build', async () => {
  const manifests = await loadManifests();
  const started = Date.now();
  const status = await loadStatus(manifests, { GITHUB_API_URL: 'http://127.0.0.1:9', GITHUB_REPOSITORY: 'o/r' });
  assert.equal(status, null);
  assert.ok(Date.now() - started < 10_000);
  assert.equal(await loadStatus(manifests, { CONNECTORS_STATUS: 'offline' }), null);
});
