// SPDX-License-Identifier: Apache-2.0
import { Button, Card, ChainStatus, Select, Table, type ChainStatusValue, type TableColumn } from '@undenia/ui';
import { useState } from 'react';
import { post, type Finding, type Sensor, type VerifyReport } from '../api';
import { useAppT } from '../i18n';
import { ErrorText, shortId, useResource } from './common';

const statusMap: Record<VerifyReport['status'], ChainStatusValue> = {
  intact: 'verified',
  incomplete: 'incomplete',
  tampered: 'tampered',
};

export function VerifyScreen() {
  const t = useAppT();
  const sensors = useResource<Sensor[]>('/v1/sensors');
  const [sensor, setSensor] = useState('');
  const [report, setReport] = useState<VerifyReport | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await post<{ report: VerifyReport }>('/v1/verify', sensor ? { sensor } : {});
      setReport(r.report);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const columns: TableColumn<Finding>[] = [
    {
      id: 'severity',
      header: t('app.verify.severity'),
      cell: (f) =>
        f.severity === 'tampered' ? t('app.verify.tampered') : f.severity === 'info' ? t('app.verify.info') : t('app.verify.incomplete'),
    },
    { id: 'code', header: t('app.verify.code'), cell: (f) => <span className="mono">{f.code}</span> },
    { id: 'sensor', header: t('app.verify.sensor'), cell: (f) => (f.sensor ? shortId(f.sensor) : '—') },
    { id: 'seq', header: t('app.verify.seq'), cell: (f) => f.seq ?? '—', align: 'end' },
    { id: 'message', header: t('app.verify.message'), cell: (f) => f.message },
  ];

  const first = report?.sensors[0];
  const tamperedSeq = report?.findings.find((f) => f.severity === 'tampered')?.seq ?? undefined;
  const unsigned = report?.sensors.reduce((n, s) => n + s.unsigned.reduce((m, r) => m + (r.to - r.from + 1), 0), 0) ?? 0;
  const bestEffort = report?.sensors.reduce((n, s) => n + (s.best_effort_events ?? 0), 0) ?? 0;

  return (
    <>
      <h1>{t('app.verify.title')}</h1>
      <p>{t('app.verify.intro')}</p>
      <div className="row">
        <Select
          label={t('app.verify.scope')}
          name="sensor"
          value={sensor}
          onChange={(e) => setSensor(e.target.value)}
          options={[
            { value: '', label: t('app.verify.allSensors') },
            ...(sensors.data ?? []).map((s) => ({ value: s.id, label: s.name || s.id })),
          ]}
        />
        <Button variant="primary" onClick={() => void run()} loading={busy}>
          {t('app.verify.run')}
        </Button>
      </div>
      <ErrorText error={error} />
      {report && (
        <div className="stack" aria-live="polite">
          <ChainStatus
            status={statusMap[report.status]}
            summary={{
              events: report.events,
              firstSeq: report.sensors.length === 1 ? (first?.first_seq ?? undefined) : undefined,
              lastSeq: report.sensors.length === 1 ? (first?.last_seq ?? undefined) : undefined,
              lastSignedSeq: report.sensors.length === 1 ? (first?.last_signed_seq ?? undefined) : undefined,
              unsignedTail: unsigned || undefined,
              firstFailureSeq: tamperedSeq,
              bestEffortEvents: bestEffort || undefined,
            }}
          />
          <Card title={t('app.verify.findings')}>
            <Table
              caption={t('app.verify.findings')}
              hideCaption
              columns={columns}
              rows={report.findings}
              getRowId={(f) => `${f.code}-${f.line ?? ''}-${f.seq ?? ''}-${f.sensor ?? ''}`}
              emptyMessage={t('app.verify.noFindings')}
              pageSize={25}
            />
          </Card>
        </div>
      )}
    </>
  );
}
