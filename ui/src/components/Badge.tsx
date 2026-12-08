// SPDX-License-Identifier: Apache-2.0
import type { HTMLAttributes, ReactNode } from 'react';
import { cx } from '../utils/cx';

export type Tone = 'neutral' | 'accent' | 'success' | 'warning' | 'danger' | 'info';

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: Tone;
  /** Filled badges are for the most important state on a screen; use sparingly. */
  filled?: boolean;
  children: ReactNode;
}

/** A short label. Its meaning is always carried by the text, never by colour alone. */
export function Badge({ tone = 'neutral', filled = false, className, children, ...rest }: BadgeProps) {
  return (
    <span className={cx('ud-badge', `ud-badge--${tone}`, filled && 'ud-badge--filled', className)} {...rest}>
      {children}
    </span>
  );
}

export interface StatusProps extends HTMLAttributes<HTMLSpanElement> {
  tone: Tone;
  /** Visible text describing the state. */
  label: ReactNode;
  /** Animates the dot for live states. Disabled when the user prefers reduced motion. */
  pulse?: boolean;
}

/** A coloured dot followed by a text label, e.g. a sensor state. */
export function Status({ tone, label, pulse = false, className, ...rest }: StatusProps) {
  return (
    <span className={cx('ud-status', `ud-status--${tone}`, className)} {...rest}>
      <span className={cx('ud-status__dot', pulse && 'ud-status__dot--pulse')} aria-hidden="true" />
      <span className="ud-status__label">{label}</span>
    </span>
  );
}
