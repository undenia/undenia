// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from 'react';
import { useIntl } from 'react-intl';
import { describeEvent } from '../events/describe';
import { isBestEffortEvent, parseEventTime, type UndeniaEvent } from '../events/types';
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';
import { Badge } from './Badge';
import { PartialCaptureBadge } from './CaptureBadge';

export interface EventTimelineProps {
  events: readonly UndeniaEvent[];
  /** Accessible name of the list. Defaults to "Event timeline". */
  label?: string;
  /** Shows the agent name on each event, for timelines that mix agents. */
  showAgent?: boolean;
  /** Sequence numbers to highlight, e.g. the first failure found by the verifier. */
  highlightSeqs?: readonly number[];
  emptyMessage?: ReactNode;
  /** Extra content per event, e.g. a link to the event details. */
  renderActions?: (event: UndeniaEvent) => ReactNode;
  className?: string;
}

/**
 * Chronological list of events (Evidence Format v1, SPEC §6). Every value
 * coming from an event is rendered as text, never as HTML, and long values
 * are clipped for display.
 */
export function EventTimeline({
  events,
  label,
  showAgent = false,
  highlightSeqs = [],
  emptyMessage,
  renderActions,
  className,
}: EventTimelineProps) {
  const t = useT();
  const intl = useIntl();

  if (events.length === 0) {
    return <p className={cx('ud-timeline__empty', className)}>{emptyMessage ?? t('ui.timeline.empty')}</p>;
  }

  return (
    <ol className={cx('ud-timeline', className)} aria-label={label ?? t('ui.timeline.label')}>
      {events.map((event) => {
        const description = describeEvent(event);
        const date = parseEventTime(event.time);
        const highlighted = highlightSeqs.includes(event.seq);
        const summary = description.summary;
        return (
          <li
            key={`${event.sensor}:${event.seq}:${event.id}`}
            className={cx(
              'ud-timeline__item',
              `ud-timeline__item--${description.tone}`,
              highlighted && 'ud-timeline__item--highlight',
            )}
            aria-current={highlighted ? 'true' : undefined}
          >
            <span className="ud-timeline__marker" aria-hidden="true" />
            <div className="ud-timeline__meta">
              <time className="ud-timeline__time" dateTime={event.time}>
                {date
                  ? intl.formatDate(date, {
                      month: 'short',
                      day: 'numeric',
                      hour: '2-digit',
                      minute: '2-digit',
                      second: '2-digit',
                    })
                  : event.time.slice(0, 40)}
              </time>
              <span className="ud-timeline__seq">{t('ui.timeline.sequence', { seq: event.seq })}</span>
            </div>
            <div className="ud-timeline__body">
              <p className="ud-timeline__title">
                <span>{t(description.kindLabel, description.kindValues)}</span>
                <code className="ud-timeline__kind">{String(event.kind).slice(0, 64)}</code>
                {showAgent && <span className="ud-timeline__agent">{event.agent?.name || event.agent?.id}</span>}
                {description.truncated && <Badge tone="warning">{t('ui.timeline.truncated')}</Badge>}
                {isBestEffortEvent(event) && <PartialCaptureBadge />}
              </p>
              {summary && (
                <p className={cx('ud-timeline__summary', 'raw' in summary && 'ud-timeline__summary--raw')}>
                  {'raw' in summary ? summary.raw : t(summary.id, summary.values)}
                </p>
              )}
            </div>
            {renderActions && <div className="ud-timeline__actions">{renderActions(event)}</div>}
          </li>
        );
      })}
    </ol>
  );
}
