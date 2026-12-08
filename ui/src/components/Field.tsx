// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from 'react';
import { useT } from '../i18n/useT';

export interface FieldProps {
  id: string;
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  required?: boolean;
  children: ReactNode;
}

export function fieldDescribedBy(id: string, hint?: ReactNode, error?: ReactNode): string | undefined {
  const ids = [hint ? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean);
  return ids.length ? ids.join(' ') : undefined;
}

/** Label, hint and error message around a form control. */
export function Field({ id, label, hint, error, required, children }: FieldProps) {
  const t = useT();
  return (
    <div className="ud-field">
      <label className="ud-field__label" htmlFor={id}>
        {label}
        {required && <span className="ud-field__required"> ({t('ui.common.required')})</span>}
      </label>
      {hint && (
        <p className="ud-field__hint" id={`${id}-hint`}>
          {hint}
        </p>
      )}
      {children}
      {error && (
        <p className="ud-field__error" id={`${id}-error`}>
          <span className="ud-visually-hidden">{t('ui.common.errorPrefix')}</span> {error}
        </p>
      )}
    </div>
  );
}
