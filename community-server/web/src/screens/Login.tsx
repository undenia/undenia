// SPDX-License-Identifier: Apache-2.0
import { Button, Card, Input } from '@undenia/ui';
import { useState, type FormEvent } from 'react';
import { ApiError, post, setCsrfToken, type SessionInfo } from '../api';
import { useAppT } from '../i18n';
import { useErrorMessage } from './common';

export function LoginScreen({ onDone }: { onDone: () => void }) {
  const t = useAppT();
  const errorMessage = useErrorMessage();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const s = await post<SessionInfo>('/v1/auth/login', { username, password });
      setCsrfToken(s.csrf_token);
      setPassword('');
      onDone();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="narrow stack">
      <h1>{t('app.login.title')}</h1>
      <Card>
        <form className="stack" onSubmit={(e) => void submit(e)}>
          <Input
            label={t('app.login.username')}
            name="username"
            autoComplete="username"
            required
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
          <Input
            label={t('app.login.password')}
            name="password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            error={error || undefined}
          />
          <Button type="submit" variant="primary" loading={busy}>
            {t('app.login.submit')}
          </Button>
        </form>
      </Card>
    </div>
  );
}

export function SetupScreen({ onDone }: { onDone: () => void }) {
  const t = useAppT();
  const errorMessage = useErrorMessage();
  const [token, setToken] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (password !== confirm) {
      setError(t('app.setup.mismatch'));
      return;
    }
    setBusy(true);
    setError('');
    try {
      await post('/v1/setup', { token: token.trim(), username, password });
      const s = await post<SessionInfo>('/v1/auth/login', { username, password });
      setCsrfToken(s.csrf_token);
      onDone();
    } catch (err) {
      setError(err instanceof ApiError && err.code === 'invalid_setup_token' ? t('app.setup.badToken') : errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="narrow stack">
      <h1>{t('app.setup.title')}</h1>
      <Card>
        <form className="stack" onSubmit={(e) => void submit(e)}>
          <p>{t('app.setup.intro')}</p>
          <Input
            label={t('app.setup.token')}
            hint={t('app.setup.tokenHint')}
            name="setup-token"
            autoComplete="off"
            required
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
          <Input
            label={t('app.login.username')}
            name="username"
            autoComplete="username"
            required
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
          <Input
            label={t('app.login.password')}
            hint={t('app.password.hint')}
            name="new-password"
            type="password"
            autoComplete="new-password"
            required
            minLength={12}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <Input
            label={t('app.setup.confirm')}
            name="confirm-password"
            type="password"
            autoComplete="new-password"
            required
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            error={error || undefined}
          />
          <Button type="submit" variant="primary" loading={busy}>
            {t('app.setup.submit')}
          </Button>
        </form>
      </Card>
    </div>
  );
}
