// SPDX-License-Identifier: Apache-2.0
import type { Theme } from '../tokens/tokens';

export type ThemePreference = Theme | 'system';

/**
 * Applies a theme to the document. `system` removes the attribute so the
 * `prefers-color-scheme` media query decides.
 */
export function applyTheme(preference: ThemePreference, root: HTMLElement = document.documentElement): void {
  if (preference === 'system') root.removeAttribute('data-theme');
  else root.setAttribute('data-theme', preference);
}

export function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'dark' || value === 'light';
}
