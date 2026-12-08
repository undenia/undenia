// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import { applyTheme, isThemePreference } from '../src/theme/theme';

describe('applyTheme', () => {
  it('sets or removes data-theme', () => {
    const root = document.createElement('html');
    applyTheme('light', root);
    expect(root.dataset.theme).toBe('light');
    applyTheme('system', root);
    expect(root.hasAttribute('data-theme')).toBe(false);
  });
  it('validates preferences', () => {
    expect(isThemePreference('dark')).toBe(true);
    expect(isThemePreference('blue')).toBe(false);
  });
});
