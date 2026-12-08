// SPDX-License-Identifier: Apache-2.0
import { forwardRef, type ReactNode, type SelectHTMLAttributes } from 'react';
import { cx } from '../utils/cx';
import { useStableId } from '../utils/useId';
import { Field, fieldDescribedBy } from './Field';

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
  /** BCP 47 language of the label, when it differs from the page. */
  lang?: string;
}

export interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, 'children'> {
  label: ReactNode;
  options: readonly SelectOption[];
  hint?: ReactNode;
  error?: ReactNode;
  /** Hides the label visually while keeping it for assistive technology. */
  hideLabel?: boolean;
}

/**
 * A styled native `<select>`: it keeps the platform's keyboard, screen reader
 * and mobile behaviour, which custom listboxes rarely match.
 */
export const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  { label, options, hint, error, id, className, required, hideLabel, ...rest },
  ref,
) {
  const selectId = useStableId(id);
  const control = (
    <span className="ud-select">
      <select
        ref={ref}
        id={selectId}
        className={cx('ud-select__control', className)}
        required={required}
        aria-invalid={error ? true : undefined}
        aria-describedby={fieldDescribedBy(selectId, hint, error)}
        {...rest}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value} disabled={o.disabled} lang={o.lang}>
            {o.label}
          </option>
        ))}
      </select>
    </span>
  );
  return (
    <Field
      id={selectId}
      label={hideLabel ? <span className="ud-visually-hidden">{label}</span> : label}
      hint={hint}
      error={error}
      required={required}
    >
      {control}
    </Field>
  );
});
