// SPDX-License-Identifier: Apache-2.0
import { forwardRef, type ButtonHTMLAttributes } from 'react';
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger';
export type ButtonSize = 'md' | 'sm';

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** Shows a spinner, disables the button and announces the busy state. */
  loading?: boolean;
}

/** Class names of a button, for links that must look like buttons. */
export function buttonClassName(variant: ButtonVariant = 'secondary', size: ButtonSize = 'md'): string {
  return cx('ud-button', `ud-button--${variant}`, size === 'sm' && 'ud-button--sm');
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = 'secondary', size = 'md', loading = false, disabled, className, children, type = 'button', ...rest },
  ref,
) {
  const t = useT();
  return (
    <button
      ref={ref}
      type={type}
      className={cx(buttonClassName(variant, size), className)}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading && (
        <>
          <span className="ud-spinner" aria-hidden="true" />
          <span className="ud-visually-hidden">{t('ui.common.loading')}</span>
        </>
      )}
      {children}
    </button>
  );
});
