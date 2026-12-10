// SPDX-License-Identifier: Apache-2.0
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';

export interface PartialCaptureBadgeProps {
  /**
   * Number of events from a best-effort capture (the verifier's
   * `sensors[].best_effort_events`). Omit for a single event.
   */
  events?: number;
  /** Adds the explanation below the label (panels, not lists). */
  detailed?: boolean;
  className?: string;
}

/**
 * "Partial capture" badge, for evidence recorded by a capture that can miss
 * events without declaring it (SPEC §6 `data.completeness`, e.g. the macOS
 * sensor without Endpoint Security). Such evidence is authentic but must
 * never be presented as a complete record. The state is spelled out, never
 * shown by colour alone, and the explanation is available as text.
 */
export function PartialCaptureBadge({ events, detailed = false, className }: PartialCaptureBadgeProps) {
  const t = useT();
  const description = t('ui.capture.partial.description');
  return (
    <span className={cx('ud-capture', detailed && 'ud-capture--detailed', className)}>
      <span className="ud-badge ud-badge--warning ud-capture__badge" title={description}>
        <svg
          className="ud-capture__icon"
          viewBox="0 0 16 16"
          width="14"
          height="14"
          aria-hidden="true"
          focusable="false"
        >
          <circle cx="8" cy="8" r="6.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeDasharray="3 2" />
        </svg>
        {t('ui.capture.partial')}
        {events !== undefined && (
          <span className="ud-capture__count">{t('ui.capture.partial.events', { count: events })}</span>
        )}
      </span>
      {detailed ? (
        <span className="ud-capture__description">{description}</span>
      ) : (
        <span className="ud-visually-hidden">{description}</span>
      )}
    </span>
  );
}
