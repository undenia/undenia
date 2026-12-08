// SPDX-License-Identifier: Apache-2.0
import { Badge, Button, Card, CodeBlock, Input, Select, Table, useToast, type TableColumn } from '@undenia/ui';
import { useState, type FormEvent } from 'react';
import { del, post, type Account, type Me, type RulesResponse, type Sensor, type Settings, type TokenInfo } from '../api';
import { useAppT, useFormatTime } from '../i18n';
import { SensorStatusBadge } from './Agents';
import { ErrorText, useErrorMessage, useResource } from './common';

function Facts({ settings }: { settings: Settings }) {
  const t = useAppT();
  const yes = t('app.common.yes');
  const no = t('app.common.no');
  const rows: [string, string][] = [
    [t('app.settings.version'), `${settings.version} (${settings.edition})`],
    [t('app.settings.retention'), settings.retention_days === 0 ? t('app.settings.retentionForever') : t('app.settings.retentionDays', { days: settings.retention_days })],
    [t('app.settings.tls'), settings.tls_mode],
    [t('app.settings.serverCert'), settings.server_cert_sha256 ?? '—'],
    [t('app.settings.grpc'), settings.grpc_listen ?? t('app.settings.disabled')],
    [t('app.settings.clientAuth'), settings.grpc_client_auth],
    [t('app.settings.sensorCa'), settings.sensor_ca_sha256 ?? '—'],
    [t('app.settings.anchoring'), settings.anchoring_enabled ? `${yes} · ${settings.anchoring_calendars.join(', ')}` : no],
    [t('app.settings.silence'), t('app.settings.minutes', { minutes: settings.sensor_silence_minutes })],
    [t('app.settings.approvalTimeout'), t('app.settings.minutes', { minutes: settings.approval_timeout_minutes })],
    [t('app.settings.sessionIdle'), t('app.settings.minutes', { minutes: settings.session_idle_minutes })],
  ];
  return (
    <dl className="facts">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt>{k}</dt>
          <dd className="mono">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

function Enrollment({ settings }: { settings: Settings | null }) {
  const t = useAppT();
  const errorMessage = useErrorMessage();
  const [name, setName] = useState('');
  const [token, setToken] = useState<{ token: string; expires_at: number } | null>(null);
  const [error, setError] = useState('');
  const fmt = useFormatTime();
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');
    try {
      setToken(await post<{ token: string; expires_at: number }>('/v1/enrollment-tokens', { name }));
      setName('');
    } catch (err) {
      setError(errorMessage(err));
    }
  };
  return (
    <Card title={t('app.enroll.title')} headingLevel={2}>
      <form className="stack" onSubmit={(e) => void submit(e)}>
        <p>{t('app.enroll.intro')}</p>
        <div className="row">
          <Input label={t('app.enroll.name')} name="sensor-name" required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} error={error || undefined} />
          <Button type="submit" variant="primary">
            {t('app.enroll.create')}
          </Button>
        </div>
        {token && (
          <div className="stack" aria-live="polite">
            <p>{t('app.enroll.once', { time: fmt(token.expires_at) })}</p>
            <CodeBlock code={token.token} label={t('app.enroll.token')} />
            {settings?.server_cert_sha256 && (
              <p className="mono">
                {t('app.enroll.pin')} {settings.server_cert_sha256}
              </p>
            )}
          </div>
        )}
      </form>
    </Card>
  );
}

function SensorsAdmin() {
  const t = useAppT();
  const toast = useToast();
  const errorMessage = useErrorMessage();
  const sensors = useResource<Sensor[]>('/v1/sensors');
  const change = async (s: Sensor, status: Sensor['status']) => {
    if (status === 'revoked' && !window.confirm(t('app.sensors.confirmRevoke'))) return;
    try {
      await post(`/v1/sensors/${s.id}/status`, { status, reason: '' });
      sensors.reload();
    } catch (e) {
      toast.show({ title: errorMessage(e), tone: 'danger' });
    }
  };
  const columns: TableColumn<Sensor>[] = [
    { id: 'name', header: t('app.sensors.name'), cell: (s) => s.name || s.id, rowHeader: true },
    { id: 'status', header: t('app.sensors.status'), cell: (s) => <SensorStatusBadge sensor={s} /> },
    { id: 'mtls', header: t('app.sensors.mtls'), cell: (s) => (s.mtls ? t('app.common.yes') : t('app.common.no')) },
    { id: 'key', header: t('app.sensors.key'), cell: (s) => <span className="mono">{s.current_key}</span> },
    {
      id: 'actions',
      header: t('app.alerts.actions'),
      cell: (s) =>
        s.status === 'revoked' ? null : (
          <span className="row">
            {s.status === 'ok' ? (
              <Button size="sm" onClick={() => void change(s, 'quarantined')}>
                {t('app.sensors.quarantine')}
              </Button>
            ) : (
              <Button size="sm" onClick={() => void change(s, 'ok')}>
                {t('app.sensors.reactivate')}
              </Button>
            )}
            <Button size="sm" variant="danger" onClick={() => void change(s, 'revoked')}>
              {t('app.sensors.revoke')}
            </Button>
          </span>
        ),
    },
  ];
  return (
    <Card title={t('app.sensors.title')}>
      <ErrorText error={sensors.error} />
      <Table caption={t('app.sensors.title')} hideCaption columns={columns} rows={sensors.data ?? []} getRowId={(s) => s.id} emptyMessage={t('app.sensors.empty')} />
    </Card>
  );
}

function Users({ me }: { me: Me }) {
  const t = useAppT();
  const toast = useToast();
  const errorMessage = useErrorMessage();
  const users = useResource<Account[]>('/v1/users');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState('member');
  const create = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await post('/v1/users', { username, password, role });
      setUsername('');
      setPassword('');
      users.reload();
      toast.show({ title: t('app.users.created'), tone: 'success' });
    } catch (err) {
      toast.show({ title: errorMessage(err), tone: 'danger' });
    }
  };
  const toggle = async (a: Account) => {
    try {
      await post(`/v1/users/${a.id}`, { disabled: !a.disabled });
      users.reload();
    } catch (err) {
      toast.show({ title: errorMessage(err), tone: 'danger' });
    }
  };
  const columns: TableColumn<Account>[] = [
    { id: 'username', header: t('app.login.username'), cell: (a) => a.username, rowHeader: true, sortValue: (a) => a.username },
    { id: 'role', header: t('app.users.role'), cell: (a) => (a.role === 'admin' ? t('app.users.admin') : t('app.users.member')) },
    {
      id: 'state',
      header: t('app.sensors.status'),
      cell: (a) => (a.disabled ? <Badge tone="warning">{t('app.users.disabled')}</Badge> : <Badge tone="success">{t('app.users.active')}</Badge>),
    },
    {
      id: 'actions',
      header: t('app.alerts.actions'),
      cell: (a) =>
        a.id === me.id ? null : (
          <Button size="sm" onClick={() => void toggle(a)}>
            {a.disabled ? t('app.users.enable') : t('app.users.disable')}
          </Button>
        ),
    },
  ];
  return (
    <Card title={t('app.users.title')}>
      <div className="stack">
        <ErrorText error={users.error} />
        <Table caption={t('app.users.title')} hideCaption columns={columns} rows={users.data ?? []} getRowId={(a) => String(a.id)} />
        <form className="row" onSubmit={(e) => void create(e)} aria-label={t('app.users.add')}>
          <Input label={t('app.login.username')} name="new-username" required value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
          <Input label={t('app.login.password')} hint={t('app.password.hint')} name="new-user-password" type="password" required minLength={12} value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
          <Select
            label={t('app.users.role')}
            name="role"
            value={role}
            onChange={(e) => setRole(e.target.value)}
            options={[
              { value: 'member', label: t('app.users.member') },
              { value: 'admin', label: t('app.users.admin') },
            ]}
          />
          <Button type="submit" variant="primary">
            {t('app.users.add')}
          </Button>
        </form>
      </div>
    </Card>
  );
}

function Tokens() {
  const t = useAppT();
  const fmt = useFormatTime();
  const toast = useToast();
  const errorMessage = useErrorMessage();
  const tokens = useResource<TokenInfo[]>('/v1/tokens');
  const [name, setName] = useState('');
  const [days, setDays] = useState('30');
  const [created, setCreated] = useState<string | null>(null);
  const create = async (e: FormEvent) => {
    e.preventDefault();
    try {
      const r = await post<{ token: string }>('/v1/tokens', { name, expires_in_days: Number(days) });
      setCreated(r.token);
      setName('');
      tokens.reload();
    } catch (err) {
      toast.show({ title: errorMessage(err), tone: 'danger' });
    }
  };
  const revoke = async (tk: TokenInfo) => {
    try {
      await del(`/v1/tokens/${tk.id}`);
      tokens.reload();
    } catch (err) {
      toast.show({ title: errorMessage(err), tone: 'danger' });
    }
  };
  const columns: TableColumn<TokenInfo>[] = [
    { id: 'name', header: t('app.tokens.name'), cell: (k) => k.name, rowHeader: true },
    { id: 'prefix', header: t('app.tokens.prefix'), cell: (k) => <span className="mono">{k.prefix}…</span> },
    { id: 'expires', header: t('app.tokens.expires'), cell: (k) => fmt(k.expires_at) },
    { id: 'used', header: t('app.tokens.lastUsed'), cell: (k) => fmt(k.last_used_at) },
    {
      id: 'actions',
      header: t('app.alerts.actions'),
      cell: (k) =>
        k.revoked_at !== null ? (
          <Badge>{t('app.tokens.revoked')}</Badge>
        ) : (
          <Button size="sm" variant="danger" onClick={() => void revoke(k)}>
            {t('app.tokens.revoke')}
          </Button>
        ),
    },
  ];
  return (
    <Card title={t('app.tokens.title')}>
      <div className="stack">
        <p>{t('app.tokens.intro')}</p>
        <Table caption={t('app.tokens.title')} hideCaption columns={columns} rows={tokens.data ?? []} getRowId={(k) => String(k.id)} emptyMessage={t('app.tokens.empty')} />
        <form className="row" onSubmit={(e) => void create(e)} aria-label={t('app.tokens.create')}>
          <Input label={t('app.tokens.name')} name="token-name" required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
          <Input label={t('app.tokens.days')} name="token-days" type="number" min={1} max={365} required value={days} onChange={(e) => setDays(e.target.value)} />
          <Button type="submit" variant="primary">
            {t('app.tokens.create')}
          </Button>
        </form>
        {created && (
          <div aria-live="polite" className="stack">
            <p>{t('app.tokens.once')}</p>
            <CodeBlock code={created} label={t('app.tokens.title')} />
          </div>
        )}
      </div>
    </Card>
  );
}

function Password() {
  const t = useAppT();
  const toast = useToast();
  const errorMessage = useErrorMessage();
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await post('/v1/me/password', { current_password: current, new_password: next });
      setCurrent('');
      setNext('');
      toast.show({ title: t('app.password.changed'), tone: 'success' });
    } catch (err) {
      toast.show({ title: errorMessage(err), tone: 'danger' });
    }
  };
  return (
    <Card title={t('app.password.title')}>
      <form className="row" onSubmit={(e) => void submit(e)}>
        <Input label={t('app.password.current')} name="current-password" type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
        <Input label={t('app.password.new')} hint={t('app.password.hint')} name="new-password" type="password" autoComplete="new-password" required minLength={12} value={next} onChange={(e) => setNext(e.target.value)} />
        <Button type="submit" variant="primary">
          {t('app.password.submit')}
        </Button>
      </form>
    </Card>
  );
}

function Rules() {
  const t = useAppT();
  const rules = useResource<RulesResponse>('/v1/rules');
  const columns: TableColumn<RulesResponse['rules'][number]>[] = [
    { id: 'title', header: t('app.rules.rule'), cell: (r) => r.title, rowHeader: true, sortValue: (r) => r.title },
    { id: 'level', header: t('app.alerts.level'), cell: (r) => r.level },
    { id: 'kinds', header: t('app.rules.kinds'), cell: (r) => <span className="mono">{r.kinds.join(', ')}</span> },
    { id: 'file', header: t('app.rules.file'), cell: (r) => <span className="mono">{r.file}</span> },
  ];
  return (
    <Card title={t('app.rules.title')}>
      <div className="stack">
        <p className="muted">{rules.data?.dir ? t('app.rules.dir', { dir: rules.data.dir }) : t('app.rules.none')}</p>
        <Table caption={t('app.rules.title')} hideCaption columns={columns} rows={rules.data?.rules ?? []} getRowId={(r) => r.id} pageSize={20} emptyMessage={t('app.rules.empty')} />
        {(rules.data?.errors.length ?? 0) > 0 && (
          <div role="alert">
            <p>{t('app.rules.errors')}</p>
            <ul>
              {rules.data?.errors.map((e) => (
                <li key={e.file} className="mono">
                  {e.file}: {e.error}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Card>
  );
}

export function SettingsScreen({ me }: { me: Me }) {
  const t = useAppT();
  const settings = useResource<Settings>('/v1/settings');
  const admin = me.role === 'admin';
  return (
    <>
      <h1>{t('app.settings.title')}</h1>
      <Card title={t('app.settings.server')}>
        <ErrorText error={settings.error} />
        {settings.data && <Facts settings={settings.data} />}
        <p className="muted">{t('app.settings.configHint')}</p>
      </Card>
      {admin && <Enrollment settings={settings.data} />}
      {admin && <SensorsAdmin />}
      {admin && <Users me={me} />}
      <Tokens />
      <Password />
      <Rules />
    </>
  );
}
