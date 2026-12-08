// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from 'react';
import { cx } from '../utils/cx';

export interface EmptyStateProps {
  title: ReactNode;
  description?: ReactNode;
  /** Primary next step, e.g. a button to add the first agent. */
  action?: ReactNode;
  /** Decorative illustration; hidden from assistive technology. */
  icon?: ReactNode;
  headingLevel?: 2 | 3 | 4;
  className?: string;
}

export function EmptyState({ title, description, action, icon, headingLevel = 2, className }: EmptyStateProps) {
  const Heading = `h${headingLevel}` as const;
  return (
    <div className={cx('ud-empty', className)}>
      {icon && (
        <div className="ud-empty__icon" aria-hidden="true">
          {icon}
        </div>
      )}
      <Heading className="ud-empty__title">{title}</Heading>
      {description && <p className="ud-empty__description">{description}</p>}
      {action && <div className="ud-empty__action">{action}</div>}
    </div>
  );
}
