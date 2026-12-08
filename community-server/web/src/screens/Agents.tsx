// SPDX-License-Identifier: Apache-2.0
import { AgentCard, Badge, Card, EmptyState, Table, type AgentStatus, type TableColumn } from '@undenia/ui';
import type { Agent, Sensor } from '../api';
import { navigate } from '../router';
import { useAppT, useFormatTime } from '../i18n';
import { ErrorText, shortId, useResource } from './common';

function agentStatus(lastSeen: number, now: number): AgentStatus {
  const age = now - lastSeen;
  if (age < 5 * 60_000) return 'active';
  if (age < 60 * 60_000) return 'idle';
  return 'stopped';
}

export function SensorStatusBadge({ sensor }: { sensor: Sensor }) {
  const t = useAppT();
  const tone = sensor.status === 'ok' ? 'success' : sensor.status === 'quarantined' ? 'warning' : 'danger';
  const label =
    sensor.status === 'ok'
      ? t('app.sensor.status.ok')
      : sensor.status === 'quarantined'
        ? t('app.sensor.status.quarantined')
        : t('app.sensor.status.revoked');
  return <Badge tone={tone}>{label}</Badge>;
}

export function AgentsScreen() {
  const t = useAppT();
  const fmt = useFormatTime();
  const agents = useResource<Agent[]>('/v1/agents');
  const sensors = useResource<Sensor[]>('/v1/sensors');
  const now = Date.now();

  const columns: TableColumn<Sensor>[] = [
    { id: 'name', header: t('app.sensors.name'), cell: (s) => s.name || shortId(s.id), sortValue: (s) => s.name, rowHeader: true },
    { id: 'id', header: t('app.sensors.id'), cell: (s) => <span className="mono">{s.id}</span> },
    { id: 'status', header: t('app.sensors.status'), cell: (s) => <SensorStatusBadge sensor={s} /> },
    { id: 'events', header: t('app.sensors.events'), cell: (s) => s.next_seq, sortValue: (s) => s.next_seq, align: 'end' },
    {
      id: 'unsigned',
      header: t('app.sensors.unsigned'),
      cell: (s) => s.unsigned_events,
      sortValue: (s) => s.unsigned_events,
      align: 'end',
    },
    { id: 'seen', header: t('app.sensors.lastSeen'), cell: (s) => fmt(s.last_seen_at), sortValue: (s) => s.last_seen_at ?? 0 },
  ];

  return (
    <>
      <h1>{t('app.agents.title')}</h1>
      <section className="stack" aria-labelledby="agents-heading">
        <h2 id="agents-heading">{t('app.agents.agents')}</h2>
        <ErrorText error={agents.error} />
        {agents.data && agents.data.length === 0 && (
          <EmptyState title={t('app.agents.empty')} description={t('app.agents.emptyHint')} headingLevel={3} />
        )}
        <div className="grid">
          {agents.data?.map((a) => (
            <AgentCard
              key={a.id}
              agent={{ id: a.id, name: a.name }}
              status={agentStatus(a.last_seen, now)}
              lastSeen={new Date(a.last_seen)}
              headingLevel={3}
              now={new Date(now)}
              actions={
                <button
                  type="button"
                  className="ud-button ud-button--secondary ud-button--sm"
                  onClick={() => navigate(`/timeline?agent=${encodeURIComponent(a.id)}`)}
                >
                  {t('app.agents.viewTimeline')}
                </button>
              }
            />
          ))}
        </div>
      </section>
      <Card title={t('app.sensors.title')}>
        <ErrorText error={sensors.error} />
        <Table
          caption={t('app.sensors.title')}
          hideCaption
          columns={columns}
          rows={sensors.data ?? []}
          getRowId={(s) => s.id}
          emptyMessage={t('app.sensors.empty')}
        />
      </Card>
    </>
  );
}
