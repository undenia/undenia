// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia design tokens.
 *
 * This file is the single source of truth. `scripts/build-tokens.mjs` turns it
 * into `tokens.css` (CSS custom properties prefixed with `--ud-`). Do not edit
 * `tokens.css` by hand: CI fails when it is out of date.
 *
 * The dark theme is the reference design. Every text/background pair used by
 * the components meets WCAG 2.2 AA contrast; `test/tokens.test.ts` enforces it.
 */

export const colorDark = {
  bg: '#0A0A0B',
  surface: '#131316',
  surfaceRaised: '#1A1A1F',
  border: '#27272D',
  borderStrong: '#3A3A42',
  /** Boundary of interactive controls: 3:1 against surfaces (WCAG 1.4.11). */
  borderControl: '#6E6E78',
  text: '#F4F4F5',
  textMuted: '#A1A1AA',
  accent: '#D7FF3D',
  accentHover: '#EEFF9E',
  onAccent: '#0A0A0B',
  /** Accent used as text or icon colour on a surface. */
  accentText: '#D7FF3D',
  success: '#D7FF3D',
  warning: '#FF8A4C',
  danger: '#FF6B6B',
  onDanger: '#0A0A0B',
  info: '#8B9CFF',
  focus: '#D7FF3D',
  overlay: 'rgba(10, 10, 11, 0.72)',
} as const;

export type ColorTokens = { readonly [K in keyof typeof colorDark]: string };

export const colorLight: ColorTokens = {
  bg: '#FAFAF7',
  surface: '#FFFFFF',
  surfaceRaised: '#F4F4F0',
  border: '#E4E4E0',
  borderStrong: '#C9C9C2',
  borderControl: '#76767F',
  text: '#0A0A0B',
  textMuted: '#52525B',
  accent: '#D7FF3D',
  accentHover: '#C6EE2C',
  onAccent: '#0A0A0B',
  accentText: '#4B5E00',
  success: '#3F4F00',
  warning: '#9A3D00',
  danger: '#B3261E',
  onDanger: '#FFFFFF',
  info: '#3B4BC8',
  focus: '#3F4F00',
  overlay: 'rgba(10, 10, 11, 0.48)',
};

export const font = {
  sans: "Geist, 'Geist Sans', system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
  mono: "'Geist Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
  display: "'Instrument Serif', Georgia, 'Times New Roman', serif",
} as const;

export const fontSize = {
  '2xs': '11px',
  xs: '12px',
  sm: '13px',
  md: '14px',
  lg: '16px',
  xl: '20px',
  '2xl': '24px',
  '3xl': '32px',
  '4xl': '44px',
  display: 'clamp(44px, 5.2vw, 76px)',
} as const;

export const fontWeight = {
  regular: '400',
  medium: '500',
  semibold: '600',
} as const;

export const lineHeight = {
  tight: '1.05',
  snug: '1.3',
  normal: '1.5',
} as const;

export const letterSpacing = {
  display: '-0.02em',
  eyebrow: '0.12em',
} as const;

export const space = {
  '0-5': '2px',
  '1': '4px',
  '1-5': '6px',
  '2': '8px',
  '2-5': '10px',
  '3': '12px',
  '4': '16px',
  '5': '20px',
  '6': '24px',
  '8': '32px',
  '10': '40px',
  '14': '56px',
} as const;

export const radius = {
  sm: '6px',
  md: '12px',
  lg: '20px',
  xl: '24px',
  pill: '999px',
} as const;

export const size = {
  /** Minimum height of buttons and inputs (WCAG 2.5.8 target size, with margin). */
  control: '44px',
  controlSm: '32px',
  contentMax: '1360px',
} as const;

export const motion = {
  fast: '120ms',
  normal: '200ms',
  easing: 'cubic-bezier(0.2, 0, 0, 1)',
} as const;

export const tokens = {
  color: { dark: colorDark, light: colorLight },
  font,
  fontSize,
  fontWeight,
  lineHeight,
  letterSpacing,
  space,
  radius,
  size,
  motion,
} as const;

export type Theme = 'dark' | 'light';

/** Converts a camelCase token name to the kebab-case used in CSS. */
export function toKebab(name: string): string {
  return name.replace(/[A-Z]/g, (m) => `-${m.toLowerCase()}`);
}

/** Name of the CSS custom property for a token, e.g. `cssVar('color', 'textMuted')`. */
export function cssVar(group: string, name: string): string {
  return `var(--ud-${toKebab(group)}-${toKebab(name)})`;
}
