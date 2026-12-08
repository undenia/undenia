// SPDX-License-Identifier: Apache-2.0
import { execFileSync } from 'node:child_process';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { colorDark, colorLight, cssVar, type ColorTokens } from '../src/tokens/tokens';

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

type Key = keyof ColorTokens;
const surfaces: Key[] = ['bg', 'surface', 'surfaceRaised'];
const textColors: Key[] = ['text', 'textMuted', 'accentText', 'success', 'warning', 'danger', 'info'];

describe.each([
  ['dark', colorDark],
  ['light', colorLight],
] as const)('%s theme contrast (WCAG 2.2 AA)', (_name, c) => {
  it.each(textColors.flatMap((t) => surfaces.map((s) => [t, s] as const)))('%s on %s ≥ 4.5:1', (t, s) => {
    expect(contrast(c[t], c[s])).toBeGreaterThanOrEqual(4.5);
  });
  it('text on filled accent and danger ≥ 4.5:1', () => {
    expect(contrast(c.onAccent, c.accent)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(c.onAccent, c.accentHover)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(c.onDanger, c.danger)).toBeGreaterThanOrEqual(4.5);
  });
  it.each(surfaces)('control borders and focus ring on %s ≥ 3:1 (WCAG 1.4.11)', (s) => {
    expect(contrast(c.borderControl, c[s])).toBeGreaterThanOrEqual(3);
    expect(contrast(c.focus, c[s])).toBeGreaterThanOrEqual(3);
  });
});

describe('tokens', () => {
  it('both themes define the same colours', () => {
    expect(Object.keys(colorLight).sort()).toEqual(Object.keys(colorDark).sort());
  });
  it('builds CSS variable names', () => {
    expect(cssVar('color', 'textMuted')).toBe('var(--ud-color-text-muted)');
  });
  it('tokens.css is generated from tokens.ts', () => {
    expect(() =>
      execFileSync(process.execPath, [join(__dirname, '../scripts/build-tokens.mjs'), '--check'], { stdio: 'pipe' }),
    ).not.toThrow();
  });
});
