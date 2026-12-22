// SPDX-License-Identifier: Apache-2.0
import { useT } from '../i18n/useT';
import type { MessageId } from '../i18n';
import { cx } from '../utils/cx';
import { PartialCaptureBadge } from './CaptureBadge';

/**
 * Outcome of a verification, as defined in SPEC §7: the verifier MUST
 * distinguish "tampered" (hash or signature mismatch, fork) from
 * "incomplete" (unsigned tail, declared gap).
 */
export type ChainStatusValue = 'verified' | 'incomplete' | 'tampered';

export interface ChainSummary {
  events?: number;
  firstSeq?: number;
  lastSeq?: number;
  lastSignedSeq?: number;
  gaps?: number;
  unsignedTail?: number;
  /** Sequence of the first event that failed verification. */
  firstFailureSeq?: number;
  /**
   * Events from a best-effort capture (verifier `best_effort_events`). When
   * positive, a "partial capture" notice is shown: the chain may be intact
   * while the capture is not complete.
   */
  bestEffortEvents?: number;
}

export interface ChainStatusProps {
  status: ChainStatusValue;
  summary?: ChainSummary;
  /** Badge only, for lists and headers. */
  compact?: boolean;
  headingLevel?: 2 | 3 | 4;
  className?: string;
}

const labels: Record<ChainStatusValue, MessageId> = {
  verified: 'ui.chainStatus.verified',
  incomplete: 'ui.chainStatus.incomplete',
  tampered: 'ui.chainStatus.tampered',
};

const descriptions: Record<ChainStatusValue, MessageId> = {
  verified: 'ui.chainStatus.verified.description',
  incomplete: 'ui.chainStatus.incomplete.description',
  tampered: 'ui.chainStatus.tampered.description',
};

function ChainIcon({ status }: { status: ChainStatusValue }) {
  return (
    <svg className="ud-chain__icon" viewBox="0 0 20 20" width="20" height="20" aria-hidden="true" focusable="false">
      <circle cx="10" cy="10" r="8.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
      {status === 'verified' && (
        <path
          d="M6 10.5l2.5 2.5L14 7.5"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.75"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      )}
      {status === 'incomplete' && <path d="M6 10h8" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" />}
      {status === 'tampered' && (
        <path d="M7 7l6 6M13 7l-6 6" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" />
      )}
    </svg>
  );
}

/** Integrity badge or panel. The state is always spelled out, never shown by colour alone. */
export function ChainStatus({ status, summary, compact = false, headingLevel = 2, className }: ChainStatusProps) {
  const t = useT();
  if (compact) {
    return (
      <>
        <span className={cx('ud-chain-badge', `ud-chain--${status}`, className)}>
          <ChainIcon status={status} />
          {t(labels[status])}
        </span>
        {summary?.bestEffortEvents ? <PartialCaptureBadge events={summary.bestEffortEvents} /> : null}
      </>
    );
  }

  const Heading = `h${headingLevel}` as const;
  const details: string[] = [];
  if (summary?.firstFailureSeq !== undefined)
    details.push(t('ui.chainStatus.firstFailure', { seq: summary.firstFailureSeq }));
  if (summary?.events !== undefined) details.push(t('ui.chainStatus.events', { count: summary.events }));
  if (summary?.firstSeq !== undefined && summary.lastSeq !== undefined)
    details.push(t('ui.chainStatus.range', { first: summary.firstSeq, last: summary.lastSeq }));
  if (summary?.lastSignedSeq !== undefined)
    details.push(t('ui.chainStatus.lastSigned', { seq: summary.lastSignedSeq }));
  if (summary?.gaps) details.push(t('ui.chainStatus.gaps', { count: summary.gaps }));
  if (summary?.unsignedTail) details.push(t('ui.chainStatus.unsignedTail', { count: summary.unsignedTail }));

  return (
    <div className={cx('ud-chain', `ud-chain--${status}`, className)}>
      <div className="ud-chain__head">
        <ChainIcon status={status} />
        <Heading className="ud-chain__title">{t(labels[status])}</Heading>
      </div>
      <p className="ud-chain__description">{t(descriptions[status])}</p>
      {summary?.bestEffortEvents ? <PartialCaptureBadge events={summary.bestEffortEvents} detailed /> : null}
      {details.length > 0 && (
        <ul className="ud-chain__details">
          {details.map((d) => (
            <li key={d}>{d}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
