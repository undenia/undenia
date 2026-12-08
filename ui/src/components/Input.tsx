// SPDX-License-Identifier: Apache-2.0
import { forwardRef, type InputHTMLAttributes, type ReactNode } from 'react';
import { cx } from '../utils/cx';
import { useStableId } from '../utils/useId';
import { Field, fieldDescribedBy } from './Field';

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'children'> {
  /** Visible label. Required: placeholders are not labels. */
  label: ReactNode;
  hint?: ReactNode;
  /** Error message. Marks the input as invalid. */
  error?: ReactNode;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  { label, hint, error, id, className, required, ...rest },
  ref,
) {
  const inputId = useStableId(id);
  return (
    <Field id={inputId} label={label} hint={hint} error={error} required={required}>
      <input
        ref={ref}
        id={inputId}
        className={cx('ud-input', className)}
        required={required}
        aria-invalid={error ? true : undefined}
        aria-describedby={fieldDescribedBy(inputId, hint, error)}
        {...rest}
      />
    </Field>
  );
});
