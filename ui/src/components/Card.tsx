// SPDX-License-Identifier: Apache-2.0
import type { HTMLAttributes, ReactNode } from 'react';
import { cx } from '../utils/cx';
import { useStableId } from '../utils/useId';

export interface CardProps extends Omit<HTMLAttributes<HTMLElement>, 'title'> {
  /** Heading of the card. When set, the card is a labelled region. */
  title?: ReactNode;
  /** Heading level of the title, to fit the page outline. */
  headingLevel?: 2 | 3 | 4;
  /** Small uppercase line above the title. */
  eyebrow?: ReactNode;
  /** Element shown at the top right, e.g. a badge or an action. */
  actions?: ReactNode;
  children?: ReactNode;
}

export function Card({ title, headingLevel = 2, eyebrow, actions, className, children, id, ...rest }: CardProps) {
  const cardId = useStableId(id);
  const Heading = `h${headingLevel}` as const;
  const headingId = `${cardId}-title`;
  const hasHeader = Boolean(title || eyebrow || actions);
  return (
    <section id={cardId} className={cx('ud-card', className)} aria-labelledby={title ? headingId : undefined} {...rest}>
      {hasHeader && (
        <div className="ud-card__header">
          <div className="ud-card__titles">
            {eyebrow && <p className="ud-eyebrow">{eyebrow}</p>}
            {title && (
              <Heading id={headingId} className="ud-card__title">
                {title}
              </Heading>
            )}
          </div>
          {actions && <div className="ud-card__actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}
