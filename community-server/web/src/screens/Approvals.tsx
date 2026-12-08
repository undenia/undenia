// SPDX-License-Identifier: Apache-2.0
import { Badge, Button, Card, CodeBlock, Dialog, EmptyState, Input, Table, useToast, type TableColumn } from '@undenia/ui';
import { useState } from 'react';
import { post, type Approval } from '../api';
import { useAppT, useFormatTime } from '../i18n';
import { ErrorText, shortId, useErrorMessage, useResource } from './common';

function StatusBadge({ status }: { status: Approval['status'] }) {
  const t = useAppT();
  switch (status) {
    case 'approved':
      return <Badge tone="success">{t('app.approvals.approved')}</Badge>;
    case 'denied':
      return <Badge tone="danger">{t('app.approvals.denied')}</Badge>;
    case 'expired':
      return <Badge tone="warning">{t('app.approvals.expired')}</Badge>;
    default:
      return <Badge tone="info">{t('app.approvals.pending')}</Badge>;
  }
}

export function ApprovalsScreen() {
  const t = useAppT();
  const fmt = useFormatTime();
  const toast = useToast();
  const errorMessage = useErrorMessage();
  const approvals = useResource<Approval[]>('/v1/approvals');
  const [deciding, setDeciding] = useState<{ approval: Approval; decision: 'approved' | 'denied' } | null>(null);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);

  const pending = (approvals.data ?? []).filter((a) => a.status === 'pending');
  const history = (approvals.data ?? []).filter((a) => a.status !== 'pending');

  const confirm = async () => {
    if (!deciding) return;
    setBusy(true);
    try {
      await post(`/v1/approvals/${encodeURIComponent(deciding.approval.request_id)}/decision`, {
        decision: deciding.decision,
        reason,
      });
      toast.show({
        title: deciding.decision === 'approved' ? t('app.approvals.approvedToast') : t('app.approvals.deniedToast'),
        tone: 'success',
      });
      setDeciding(null);
      setReason('');
      approvals.reload();
    } catch (e) {
      toast.show({ title: errorMessage(e), tone: 'danger' });
    } finally {
      setBusy(false);
    }
  };

  const columns: TableColumn<Approval>[] = [
    { id: 'action', header: t('app.approvals.action'), cell: (a) => a.action, rowHeader: true },
    { id: 'agent', header: t('app.approvals.agent'), cell: (a) => a.agent_id },
    { id: 'status', header: t('app.approvals.status'), cell: (a) => <StatusBadge status={a.status} /> },
    { id: 'by', header: t('app.approvals.decidedBy'), cell: (a) => a.decided_by ?? '—' },
    { id: 'when', header: t('app.approvals.requestedAt'), cell: (a) => fmt(a.requested_at), sortValue: (a) => a.requested_at },
    {
      id: 'recorded',
      header: t('app.approvals.recorded'),
      cell: (a) => (a.recorded_seq !== null ? `#${a.recorded_seq}` : t('app.approvals.notRecorded')),
    },
  ];

  return (
    <>
      <h1>{t('app.approvals.title')}</h1>
      <p>{t('app.approvals.intro')}</p>
      <ErrorText error={approvals.error} />
      <section className="stack" aria-labelledby="pending-heading">
        <h2 id="pending-heading">{t('app.approvals.pendingTitle')}</h2>
        {pending.length === 0 && <EmptyState title={t('app.approvals.none')} headingLevel={3} />}
        {pending.map((a) => (
          <Card
            key={a.request_id}
            headingLevel={3}
            title={a.action}
            eyebrow={t('app.approvals.from', { agent: a.agent_id, sensor: shortId(a.sensor) })}
            actions={
              <span className="row">
                <Button variant="primary" onClick={() => setDeciding({ approval: a, decision: 'approved' })}>
                  {t('app.approvals.approve')}
                </Button>
                <Button variant="danger" onClick={() => setDeciding({ approval: a, decision: 'denied' })}>
                  {t('app.approvals.deny')}
                </Button>
              </span>
            }
          >
            <p className="muted">{t('app.approvals.expires', { time: fmt(a.expires_at) })}</p>
            {Object.keys(a.details).length > 0 && (
              <CodeBlock code={JSON.stringify(a.details, null, 2)} language="json" label={t('app.approvals.details')} />
            )}
          </Card>
        ))}
      </section>
      <Card title={t('app.approvals.history')}>
        <Table
          caption={t('app.approvals.history')}
          hideCaption
          columns={columns}
          rows={history}
          getRowId={(a) => a.request_id}
          emptyMessage={t('app.approvals.noHistory')}
          pageSize={25}
        />
      </Card>
      <Dialog
        open={deciding !== null}
        onClose={() => setDeciding(null)}
        role="alertdialog"
        title={deciding?.decision === 'approved' ? t('app.approvals.confirmApprove') : t('app.approvals.confirmDeny')}
        description={deciding?.approval.action}
        footer={
          <span className="row">
            <Button onClick={() => setDeciding(null)}>{t('app.common.cancel')}</Button>
            <Button
              variant={deciding?.decision === 'approved' ? 'primary' : 'danger'}
              onClick={() => void confirm()}
              loading={busy}
            >
              {deciding?.decision === 'approved' ? t('app.approvals.approve') : t('app.approvals.deny')}
            </Button>
          </span>
        }
      >
        <Input
          label={t('app.approvals.reason')}
          hint={t('app.approvals.reasonHint')}
          name="reason"
          maxLength={1000}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </Dialog>
    </>
  );
}
