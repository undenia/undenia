import assert from 'node:assert/strict';
import { test } from 'node:test';
import { buildPolicy, inlineSources } from './csp.mjs';

test('extracts inline scripts and style attributes only', () => {
  const html = `<script src="/a.js"></script><script>console.log(1)</script>
    <script type="application/ld+json">{}</script><p style="--x: 1&amp;2"></p><style>p{}</style>`;
  const { scripts, styleAttrs, inlineStyles } = inlineSources(html);
  assert.deepEqual(scripts, ['console.log(1)']);
  assert.deepEqual(styleAttrs, ['--x: 1&2']);
  assert.deepEqual(inlineStyles, ['p{}']);
});

test('policy never allows unsafe-inline, eval or third-party origins', () => {
  const policy = buildPolicy({
    scriptHashes: new Set(["'sha256-abc'"]),
    styleAttrHashes: new Set(["'sha256-def'"]),
    styleHashes: new Set(),
  });
  assert.doesNotMatch(policy, /unsafe-inline|'unsafe-eval'|https?:/);
  assert.match(policy, /default-src 'none'/);
  assert.match(policy, /frame-ancestors 'none'/);
  assert.match(policy, /script-src 'self' 'wasm-unsafe-eval' 'sha256-abc'/);
});
