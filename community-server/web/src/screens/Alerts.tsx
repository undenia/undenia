// SPDX-License-Identifier: Apache-2.0
import { Button, Table, Tabs, useToast, type TableColumn } from '@undenia/ui';
import { useState } from 'react';
import { post, type Alert, type AlertPage } from '../api';
import { useAppT, useFormatTime, type AppMessageId } from '../i18n';
import { ErrorText, LevelBadge, shortId, useErrorMessage, useResource } from './common';

/** Integrity alerts have translated titles; rule alerts use the rule title. */
const integrityTitles: Record<string, AppMessageId> = {
  chain_broken: 'app.integrity.chain_broken',
  fork: 'app.integrity.fork',
  out_of_order: 'app.integrity.out_of_order',
  checkpoint_rollback: 'app.integrity.checkpoint_rollback',
  head_mismatch: 'app.integrity.head_mismatch',
  bad_signature: 'app.integrity.bad_signature',
  key_mismatch: 'app.integrity.key_mismatch',
  invalid_key_rotation: 'app.integrity.invalid_key_rotation',
  sensor_mismatch: 'app.integrity.sensor_mismatch',
  sequence_gap: 'app.integrity.sequence_gap',
  declared_gap: 'app.integrity.declared_gap',
  sensor_silent: 'app.integrity.sensor_silent',
  sensor_stopped: 'app.integrity.sensor_stopped',
  approval_mismatch: 'app.integrity.approval_mismatch',
  anchor_failed: 'app.integrity.anchor_failed',
};

type Filter = 'open' | 'acknowledged' | 'closed';

function AlertTable({ status }: { status: Filter }) {
  const t = useAppT();
  const fmt = useFormatTime();
  const toast = useToast();
  const errorMessage = useErrorMessage();
  const alerts = useResource<AlertPage>(`/v1/alerts?status=${status}&limit=500`);
  const [busy, setBusy] = useState<number | null>(null);

  const change = async (a: Alert, next: Filter) => {
    setBusy(a.id);
    try {
      await post(`/v1/alerts/${a.id}`, { status: next });
      alerts.reload();
    } catch (e) {
      toast.show({ title: errorMessage(e), tone: 'danger' });
    } finally {
      setBusy(null);
    }
  };

  const title = (a: Alert) => {
    const id = a.source === 'integrity' ? integrityTitles[a.code] : undefined;
    return id ? t(id) : a.title;
  };

  const columns: TableColumn<Alert>[] = [
    { id: 'level', header: t('app.alerts.level'), cell: (a) => <LevelBadge level={a.level} /> },
    { id: 'title', header: t('app.alerts.alert'), cell: title, rowHeader: true },
    {
      id: 'source',
      header: t('app.alerts.source'),
      cell: (a) => (a.source === 'rule' ? t('app.alerts.sourceRule') : t('app.alerts.sourceIntegrity')),
    },
    {
      id: 'where',
      header: t('app.alerts.where'),
      cell: (a) => (
        <span className="mono">
          {a.sensor ? shortId(a.sensor) : '—'}
          {a.seq !== null ? ` #${a.seq}` : ''}
          {a.agent_id ? ` · ${a.agent_id}` : ''}
        </span>
      ),
    },
    { id: 'created', header: t('app.alerts.created'), cell: (a) => fmt(a.created_at), sortValue: (a) => a.created_at },
    {
      id: 'actions',
      header: t('app.alerts.actions'),
      cell: (a) => (
        <span className="row">
          {status !== 'acknowledged' && (
            <Button size="sm" onClick={() => void change(a, 'acknowledged')} loading={busy === a.id}>
              {t('app.alerts.acknowledge')}
            </Button>
          )}
          {status !== 'closed' && (
            <Button size="sm" onClick={() => void change(a, 'closed')} loading={busy === a.id}>
              {t('app.alerts.close')}
            </Button>
          )}
          {status !== 'open' && (
            <Button size="sm" variant="ghost" onClick={() => void change(a, 'open')} loading={busy === a.id}>
              {t('app.alerts.reopen')}
            </Button>
          )}
        </span>
      ),
    },
  ];

  return (
    <>
      <ErrorText error={alerts.error} />
      <Table
        caption={t('app.alerts.title')}
        hideCaption
        columns={columns}
        rows={alerts.data?.items ?? []}
        getRowId={(a) => String(a.id)}
        emptyMessage={t('app.alerts.empty')}
        pageSize={50}
      />
    </>
  );
}

export function AlertsScreen() {
  const t = useAppT();
  return (
    <>
      <h1>{t('app.alerts.title')}</h1>
      <Tabs
        label={t('app.alerts.title')}
        items={[
          { id: 'open', label: t('app.alerts.open'), content: <AlertTable status="open" /> },
          { id: 'acknowledged', label: t('app.alerts.acknowledged'), content: <AlertTable status="acknowledged" /> },
          { id: 'closed', label: t('app.alerts.closed'), content: <AlertTable status="closed" /> },
        ]}
      />
    </>
  );
}
