// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from 'react';
import { useIntl } from 'react-intl';
import type { MessageId } from '../i18n';
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';
import { formatRelative } from '../utils/relativeTime';
import { Status, type Tone } from './Badge';
import { ChainStatus, type ChainStatusValue } from './ChainStatus';

export type AgentStatus = 'active' | 'idle' | 'silent' | 'stopped';

export interface AgentCardProps {
  agent: { id: string; name: string };
  /** Detected agent type, e.g. `claude-code`, `codex`. */
  kind?: string;
  host?: string;
  model?: string;
  status: AgentStatus;
  lastSeen?: Date;
  eventsToday?: number;
  chain?: ChainStatusValue;
  /** Makes the agent name a link, e.g. to its sessions. */
  href?: string;
  actions?: ReactNode;
  headingLevel?: 2 | 3 | 4;
  /** Reference time for "last seen"; defaults to now. */
  now?: Date;
  className?: string;
}

const statusLabels: Record<AgentStatus, MessageId> = {
  active: 'ui.agentCard.status.active',
  idle: 'ui.agentCard.status.idle',
  silent: 'ui.agentCard.status.silent',
  stopped: 'ui.agentCard.status.stopped',
};

const statusTones: Record<AgentStatus, Tone> = {
  active: 'success',
  idle: 'neutral',
  silent: 'danger',
  stopped: 'warning',
};

export function AgentCard({
  agent,
  kind,
  host,
  model,
  status,
  lastSeen,
  eventsToday,
  chain,
  href,
  actions,
  headingLevel = 3,
  now,
  className,
}: AgentCardProps) {
  const t = useT();
  const intl = useIntl();
  const Heading = `h${headingLevel}` as const;
  const name = agent.name || t('ui.agentCard.unnamed');

  return (
    <article className={cx('ud-agent', className)}>
      <div className="ud-agent__header">
        <div className="ud-agent__titles">
          {kind && <p className="ud-eyebrow">{kind}</p>}
          <Heading className="ud-agent__name">{href ? <a href={href}>{name}</a> : name}</Heading>
        </div>
        <Status tone={statusTones[status]} label={t(statusLabels[status])} pulse={status === 'active'} />
      </div>
      <dl className="ud-agent__facts">
        {host && (
          <div>
            <dt>{t('ui.agentCard.host')}</dt>
            <dd>{host}</dd>
          </div>
        )}
        {model && (
          <div>
            <dt>{t('ui.agentCard.model')}</dt>
            <dd>{model}</dd>
          </div>
        )}
        {lastSeen && (
          <div>
            <dt>{t('ui.agentCard.lastSeen')}</dt>
            <dd>
              <time dateTime={lastSeen.toISOString()}>{formatRelative(intl, lastSeen, now)}</time>
            </dd>
          </div>
        )}
      </dl>
      {(eventsToday !== undefined || chain || actions) && (
        <div className="ud-agent__footer">
          {eventsToday !== undefined && (
            <p className="ud-agent__events">{t('ui.agentCard.events', { count: eventsToday })}</p>
          )}
          {chain && <ChainStatus status={chain} compact />}
          {actions && <div className="ud-agent__actions">{actions}</div>}
        </div>
      )}
    </article>
  );
}
